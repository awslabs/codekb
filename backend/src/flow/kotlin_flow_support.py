"""Kotlin-specific flow analysis support methods."""

from typing import Dict, List, Optional, Tuple, Any


def extract_kotlin_parameter_types(
    node: Any, function_start_line: int, get_node_text_fn
) -> Dict[str, str]:
    """Extract parameter type annotations from Kotlin function declaration."""
    param_types = {}

    if node.type == "function_declaration" and node.start_point[0] == function_start_line:
        for child in node.children:
            if child.type == "function_value_parameters":
                for param_child in child.children:
                    if param_child.type == "parameter":
                        param_name = None
                        type_name = None
                        for subchild in param_child.children:
                            if subchild.type == "identifier":
                                param_name = get_node_text_fn(subchild)
                            elif subchild.type == "user_type":
                                type_name = get_node_text_fn(subchild)
                            elif subchild.type == "nullable_type":
                                type_name = get_node_text_fn(subchild)
                        if param_name and type_name:
                            param_types[param_name] = type_name
        return param_types

    for child in node.children:
        param_types.update(
            extract_kotlin_parameter_types(child, function_start_line, get_node_text_fn)
        )

    return param_types


def extract_kotlin_assignment_type(
    node: Any, get_node_text_fn
) -> Tuple[Optional[str], Optional[str]]:
    """Extract (var_name, type_name) from Kotlin property declaration."""
    var_name = None
    type_name = None

    # property_declaration contains variable_declaration with optional type annotation
    for child in node.children:
        if child.type == "variable_declaration":
            for subchild in child.children:
                if subchild.type == "identifier":
                    var_name = get_node_text_fn(subchild)
                elif subchild.type == "user_type":
                    type_name = get_node_text_fn(subchild)
                elif subchild.type == "nullable_type":
                    type_name = get_node_text_fn(subchild)

    # If no explicit type, try to infer from constructor call on the right side
    if var_name and not type_name:
        for child in node.children:
            if child.type == "call_expression":
                if child.children:
                    func_node = child.children[0]
                    if func_node.type == "identifier":
                        # val user = User(...) -> type is User
                        type_name = get_node_text_fn(func_node)

    return var_name, type_name


def get_kotlin_parameter_names(node: Any, function_start_line: int, get_node_text_fn) -> List[str]:
    """Extract Kotlin parameter names in order."""
    param_names = []

    if node.type == "function_declaration" and node.start_point[0] == function_start_line:
        for child in node.children:
            if child.type == "function_value_parameters":
                for param_child in child.children:
                    if param_child.type == "parameter":
                        for subchild in param_child.children:
                            if subchild.type == "identifier":
                                param_names.append(get_node_text_fn(subchild))
                                break
        if param_names:
            return param_names

    for child in node.children:
        result = get_kotlin_parameter_names(child, function_start_line, get_node_text_fn)
        if result:
            return result

    return param_names


# Declarations that can name a base type, and the clause that names it. A class
# lists its superclass and interfaces after a colon; the grammar folds both into
# one `delegation_specifiers` node, which keeps declaration order.
_HERITAGE_DECLARATION_TYPES = frozenset({"class_declaration", "object_declaration"})
_HERITAGE_NODE_TYPE = "delegation_specifiers"


def extract_kotlin_supertypes(node: Any, get_node_text_fn) -> Dict[str, List[str]]:
    """Return the delegated base types of every class or object in a file.

    Maps a declaration's simple name to the simple names it extends or
    implements, in declaration order. The call graph follows these to resolve
    ``this.m()`` and ``super.m()`` against the caller's own class and the bases
    it inherits from. Only the written name is returned, so a base that the
    repository does not declare finds no class component and yields no edge.
    """
    supertypes: Dict[str, List[str]] = {}
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in _HERITAGE_DECLARATION_TYPES:
            name_node = current.child_by_field_name("name")
            class_name = get_node_text_fn(name_node) if name_node is not None else None
            if class_name:
                names = supertypes.setdefault(class_name, [])
                for child in current.children:
                    if child.type == _HERITAGE_NODE_TYPE:
                        names.extend(_delegated_type_names(child, get_node_text_fn))
        stack.extend(reversed(current.children))
    return supertypes


def _delegated_type_names(node: Any, get_node_text_fn) -> List[str]:
    """Simple names of the types one ``:`` delegation list declares.

    A superclass is written ``Items()`` and arrives as a ``constructor_invocation``
    over a ``user_type``; an interface arrives as the ``user_type`` itself.
    """
    names: List[str] = []
    for spec in node.children:
        if spec.type != "delegation_specifier":
            continue
        for child in spec.children:
            type_node = child
            if child.type == "constructor_invocation":
                type_node = next((c for c in child.children if c.type == "user_type"), None)
            if type_node is None or type_node.type != "user_type":
                continue
            simple = _simple_type_name(get_node_text_fn(type_node))
            if simple:
                names.append(simple)
    return names


def _simple_type_name(text: Optional[str]) -> Optional[str]:
    """``com.x.Other<String>`` -> ``Other``, the name a class component keys on."""
    if not text:
        return None
    name = text.split("<", 1)[0].strip().rstrip("?")
    name = name.rsplit(".", 1)[-1].strip()
    return name or None
