"""
Java-specific parser implementation.
"""

from typing import Dict, List, Optional, Any
from pathlib import Path

from .base_parser import BaseLanguageParser
from ..core.models import (
    Component,
    ComponentType,
    ComponentAttributes,
    IdScheme,
    Parameter,
    Visibility,
)


class JavaParser(BaseLanguageParser):
    """Java-specific parser implementation."""

    def get_call_node_types(self) -> List[str]:
        """Return AST node types that represent function calls in Java."""
        return ["method_invocation"]

    def get_function_node_types(self) -> List[str]:
        """Return AST node types that represent function definitions in Java."""
        return ["method_declaration", "constructor_declaration"]

    def extract_call_name(self, function_node: Any) -> Optional[str]:
        """Extract the called name from a Java call node.

        The framework hands us the FIRST child of the ``method_invocation``
        node. In tree-sitter-java a ``recv.method(args)`` invocation lays the
        receiver, ``.``, method name, and arguments out as *sibling* children —
        so that first child is the receiver (``recv``), not the method. Reading
        it alone drops ``method`` and binds the call to whatever component
        happens to share the receiver's simple name. Resolve the real target
        from the enclosing ``method_invocation``'s ``object``/``name`` fields
        instead; fall back to the node itself only when there is no invocation
        (keeps bare identifiers and ``field_access`` working).
        """
        invocation = getattr(function_node, "parent", None)
        if invocation is not None and invocation.type == "method_invocation":
            name_node = invocation.child_by_field_name("name")
            if name_node is None:
                return None
            method_name = self._get_node_text_simple(name_node)
            object_node = invocation.child_by_field_name("object")
            if object_node is not None:
                return f"{self._get_node_text_simple(object_node)}.{method_name}"
            return method_name

        if function_node.type == "identifier":
            return self._get_node_text_simple(function_node)
        elif function_node.type == "field_access":
            # Java method call: obj.method()
            if function_node.children and len(function_node.children) >= 3:
                object_node = function_node.children[0]
                method_name_node = function_node.children[2]
                object_name = self._get_node_text_simple(object_node)
                method_name = self._get_node_text_simple(method_name_node)
                return f"{object_name}.{method_name}"
        return None

    def extract_components(
        self, root_node: Any, source_code: bytes, file_path: Path
    ) -> List[Component]:
        """Extract components from Java syntax tree."""
        components: List[Component] = []
        source_lines = source_code.decode("utf-8").split("\n")

        # V2 only. A method declared inside an anonymous class body
        # (`new Runnable() { void run() {...} }`) or inside an enum constant
        # body (`OPEN { ... }`) is not a member of the enclosing class or enum.
        # Indexing it there gives that class methods it does not declare, and —
        # when the anonymous class declares a name the enclosing class declares
        # too, such as `toString` — makes `_disambiguate_overloads` treat the two
        # as overloads and hash BOTH ids. The enclosing method then loses its
        # plain id, and a call through a field of the enclosing type can bind to
        # the anonymous one instead.
        #
        # So an anonymous class becomes a component of its own, named the way
        # javac names it (`Orders$1`, numbered in document order among the
        # anonymous classes of the same owner) and nested under the innermost
        # indexed type the literal sits in. Its body's declarations hang off it,
        # keeping the enclosing class untouched while the calls in that body
        # stay attributable. An enum constant with a body becomes a component
        # too, so its overrides hang off the constant (`Status.OPEN.terminal`)
        # instead of overloading the abstract method of the enum.
        #
        # Both add components and change ids, so legacy V1 spaces keep the old
        # indexing for refresh stability; they adopt this on a full V2 reindex.
        index_anonymous_members = self._scheme == IdScheme.V2_PATH
        anonymous_counts: Dict[Optional[str], int] = {}

        def extract_from_node(node: Any, parent_component: Optional[str] = None) -> None:
            if node.type in ["method_declaration", "constructor_declaration"]:
                component = self._extract_method_component(
                    node, source_lines, file_path, parent_component
                )
                if component:
                    components.append(component)

            elif node.type in [
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
                "annotation_type_declaration",
            ]:
                component = self._extract_class_component(
                    node, source_lines, file_path, parent_component
                )
                if component:
                    components.append(component)
                    for child in node.children:
                        if child.type in [
                            "class_body",
                            "interface_body",
                            "enum_body",
                            "annotation_type_body",
                        ]:
                            for grandchild in child.children:
                                extract_from_node(grandchild, component.id)

            elif node.type == "field_declaration":
                component = self._extract_field_component(
                    node, source_lines, file_path, parent_component
                )
                if component:
                    components.append(component)

            elif index_anonymous_members and node.type == "enum_constant":
                component = self._extract_enum_constant_component(
                    node, source_lines, file_path, parent_component
                )
                if component:
                    components.append(component)
                    for child in node.children:
                        if child.type == "class_body":
                            for grandchild in child.children:
                                extract_from_node(grandchild, component.id)
                        else:
                            # Constants are allowed to take arguments, which may
                            # hold further literals of their own.
                            extract_from_node(child, parent_component)
                    return

            elif index_anonymous_members and node.type == "object_creation_expression":
                component = self._extract_anonymous_class_component(
                    node, source_lines, file_path, parent_component, anonymous_counts
                )
                if component:
                    components.append(component)
                    for child in node.children:
                        if child.type == "class_body":
                            for grandchild in child.children:
                                extract_from_node(grandchild, component.id)
                        else:
                            # Constructor arguments may hold lambdas or further
                            # anonymous classes; they do not belong to this one.
                            extract_from_node(child, parent_component)
                    return

            if node.type not in [
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
                "annotation_type_declaration",
            ]:
                for child in node.children:
                    extract_from_node(child, parent_component)

        extract_from_node(root_node)
        return components

    def extract_function_parameters(
        self, function_node: Any, source_lines: List[str]
    ) -> List[Parameter]:
        """Extract parameters from Java method/constructor node."""
        parameters: List[Parameter] = []

        try:
            for child in function_node.children:
                if child.type == "formal_parameters":
                    for param_child in child.children:
                        if param_child.type == "formal_parameter":
                            param_name = self._extract_parameter_name(param_child, source_lines)
                            if param_name:
                                parameters.append(Parameter(name=param_name, required=True))
                        elif param_child.type == "spread_parameter":
                            param_name = self._extract_parameter_name(param_child, source_lines)
                            if param_name:
                                parameters.append(Parameter(name=param_name, required=True))
        except Exception:
            pass

        return parameters

    def _extract_parameter_name(self, param_node: Any, source_lines: List[str]) -> Optional[str]:
        """Extract parameter name from formal_parameter node."""
        for child in param_node.children:
            if child.type == "variable_declarator":
                for grandchild in child.children:
                    if grandchild.type == "identifier":
                        return self._get_node_text(grandchild, source_lines)
            elif child.type == "identifier":
                return self._get_node_text(child, source_lines)
        return None

    def _extract_method_component(
        self, node: Any, source_lines: List[str], file_path: Path, parent_component: Optional[str]
    ) -> Optional[Component]:
        """Extract Java method/constructor component."""
        try:
            method_name = None
            is_constructor = node.type == "constructor_declaration"

            for child in node.children:
                if child.type == "identifier":
                    method_name = self._get_node_text(child, source_lines)
                    break

            if not method_name:
                return None

            component_id = self.make_id(file_path, method_name, parent_component)

            parameters = self.extract_function_parameters(node, source_lines)
            visibility = self._extract_visibility(node, source_lines)

            attributes = ComponentAttributes(
                signature=self._extract_signature(node, source_lines),
                parameters=parameters,
                visibility=visibility,
                line_count=node.end_point[0] - node.start_point[0] + 1,
                is_static=self._has_modifier(node, "static"),
                is_abstract=self._has_modifier(node, "abstract"),
                is_final=self._has_modifier(node, "final"),
            )

            component_type = ComponentType.CONSTRUCTOR if is_constructor else ComponentType.METHOD

            return self._create_component(
                component_id, component_type, node, file_path, "java", attributes, parent_component
            )
        except Exception:
            return None

    def _extract_class_component(
        self, node: Any, source_lines: List[str], file_path: Path, parent_component: Optional[str]
    ) -> Optional[Component]:
        """Extract Java class/interface/enum/record component."""
        try:
            name = None
            for child in node.children:
                if child.type == "identifier":
                    name = self._get_node_text(child, source_lines)
                    break

            if not name:
                return None

            component_id = self.make_id(file_path, name, parent_component)

            component_type = self._determine_class_type(node)
            visibility = self._extract_visibility(node, source_lines)

            attributes = ComponentAttributes(
                signature=self._extract_signature(node, source_lines),
                visibility=visibility,
                line_count=node.end_point[0] - node.start_point[0] + 1,
                is_static=self._has_modifier(node, "static"),
                is_abstract=self._has_modifier(node, "abstract"),
                is_final=self._has_modifier(node, "final"),
            )

            return self._create_component(
                component_id, component_type, node, file_path, "java", attributes, parent_component
            )
        except Exception:
            return None

    def _extract_field_component(
        self, node: Any, source_lines: List[str], file_path: Path, parent_component: Optional[str]
    ) -> Optional[Component]:
        """Extract Java field/variable component."""
        try:
            field_name = None
            for child in node.children:
                if child.type == "variable_declarator":
                    for grandchild in child.children:
                        if grandchild.type == "identifier":
                            field_name = self._get_node_text(grandchild, source_lines)
                            break
                    if field_name:
                        break

            if not field_name:
                return None

            component_id = self.make_id(file_path, field_name, parent_component)

            visibility = self._extract_visibility(node, source_lines)
            is_constant = self._has_modifier(node, "static") and self._has_modifier(node, "final")

            component_type = ComponentType.CONSTANT if is_constant else ComponentType.VARIABLE

            attributes = ComponentAttributes(
                signature=self._extract_signature(node, source_lines),
                visibility=visibility,
                line_count=node.end_point[0] - node.start_point[0] + 1,
                is_static=self._has_modifier(node, "static"),
                is_final=self._has_modifier(node, "final"),
            )

            return self._create_component(
                component_id, component_type, node, file_path, "java", attributes, parent_component
            )
        except Exception:
            return None

    def _extract_anonymous_class_component(
        self,
        node: Any,
        source_lines: List[str],
        file_path: Path,
        parent_component: Optional[str],
        anonymous_counts: Dict[Optional[str], int],
    ) -> Optional[Component]:
        """Extract the class an anonymous `new T() { ... }` declares.

        V2 only — the caller gates on the id scheme, because the component is
        new and its id changes. It is a class of its own, so the methods in its
        body do not land on the enclosing class and a same-named method is not
        an overload of the class's own. Named the way javac names it: the
        owner's simple name plus the literal's position among that owner's
        anonymous classes in the file (`Orders$1`). The count lives in
        ``anonymous_counts`` for this extraction only, so numbering is stable
        across runs and file orders. Returns None for a plain `new T()`: a
        literal without a body declares no type.
        """
        try:
            if not any(child.type == "class_body" for child in node.children):
                return None

            owner = (parent_component or "").rsplit(".", 1)[-1] or "Anonymous"
            ordinal = anonymous_counts.get(parent_component, 0) + 1
            anonymous_counts[parent_component] = ordinal
            component_id = self.make_id(file_path, f"{owner}${ordinal}", parent_component)

            attributes = ComponentAttributes(
                signature=self._extract_signature(node, source_lines),
                visibility=self._extract_visibility(node, source_lines),
                line_count=node.end_point[0] - node.start_point[0] + 1,
            )

            return self._create_component(
                component_id,
                ComponentType.CLASS,
                node,
                file_path,
                "java",
                attributes,
                parent_component,
            )
        except Exception:
            return None

    def _extract_enum_constant_component(
        self, node: Any, source_lines: List[str], file_path: Path, parent_component: Optional[str]
    ) -> Optional[Component]:
        """Extract an enum constant that declares a body (`OPEN { ... }`).

        V2 only — the caller gates on the id scheme. The constant is what the
        body's overrides belong to (`Status.OPEN.terminal`), so it needs a
        component of its own; otherwise they are indexed as methods of the enum
        and become overloads of the abstract method it declares. A constant
        without a body declares nothing and is left out, as before.
        """
        try:
            if not any(child.type == "class_body" for child in node.children):
                return None
            name_node = node.child_by_field_name("name")
            if name_node is None:
                return None
            name = self._get_node_text(name_node, source_lines)
            if not name:
                return None

            component_id = self.make_id(file_path, name, parent_component)

            attributes = ComponentAttributes(
                signature=self._extract_signature(node, source_lines),
                visibility=self._extract_visibility(node, source_lines),
                line_count=node.end_point[0] - node.start_point[0] + 1,
            )

            return self._create_component(
                component_id,
                ComponentType.CONSTANT,
                node,
                file_path,
                "java",
                attributes,
                parent_component,
            )
        except Exception:
            return None

    def _extract_visibility(self, node: Any, source_lines: List[str]) -> Visibility:
        """Extract visibility modifier from node."""
        for child in node.children:
            if child.type == "modifiers":
                text = self._get_node_text(child, source_lines).lower()
                if "public" in text:
                    return Visibility.PUBLIC
                elif "protected" in text:
                    return Visibility.PROTECTED
                elif "private" in text:
                    return Visibility.PRIVATE
        return Visibility.PACKAGE

    def _has_modifier(self, node: Any, modifier: str) -> bool:
        """Check if node has specific modifier."""
        for child in node.children:
            if child.type == "modifiers":
                for mod_child in child.children:
                    if mod_child.type == modifier:
                        return True
        return False

    def _extract_signature(self, node: Any, source_lines: List[str]) -> str:
        """Extract method/class signature."""
        text = self._get_node_text(node, source_lines)
        lines = text.split("\n")
        if len(lines) > 1:
            return lines[0][:200]
        return text[:200]

    def _determine_class_type(self, node: Any) -> ComponentType:
        """Determine component type based on node type."""
        if node.type == "interface_declaration":
            return ComponentType.INTERFACE
        elif node.type == "enum_declaration":
            return ComponentType.ENUM
        elif node.type == "record_declaration":
            return ComponentType.CLASS
        elif node.type == "annotation_type_declaration":
            return ComponentType.INTERFACE
        return ComponentType.CLASS
