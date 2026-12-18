"""Kotlin-specific flow analysis support methods."""

from typing import Callable, Dict, List, Optional, Set, Tuple, Any

# tree-sitter-kotlin node types for class-property type extraction.
_CLASS_NODE_TYPES = frozenset({"class_declaration", "object_declaration"})
_CLASS_BODY = "class_body"
_PRIMARY_CONSTRUCTOR = "primary_constructor"
_CLASS_PARAMETER = "class_parameter"
_PROPERTY_DECLARATION = "property_declaration"
_PROPERTY_KEYWORDS = frozenset({"val", "var"})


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


def extract_kotlin_field_types(
    root_node: Any, get_node_text_fn: Callable[[Any], str]
) -> List[Tuple[str, str, str]]:
    """Return ``(declaring_class, property_name, type_name)`` for every class
    property whose declared type is a simple class name.

    A Kotlin method routinely calls through a class property -- a constructor
    ``private val repo: Repo`` or a body ``val repo: Repo = Repo()`` -- as
    ``repo.count()`` or ``this.repo.count()``. The resolver only knows a
    receiver's type for *local* variables, so without this the edge is dropped.
    This mirrors the Java/Dart/TypeScript field mechanisms.

    Two declarations count: a primary-constructor parameter carrying ``val`` or
    ``var`` (a plain parameter is not a property), and a ``property_declaration``
    directly in the class's own body, typed by annotation or, failing that, by a
    constructor call (``val repo = Repo()``). ``Repo?`` is read as ``Repo``.
    Only a simple class name is reported; generics (``List<Repo>``), qualified
    names (``a.b.Repo``) and anything untyped are skipped to keep resolution
    high-precision. Each triple is scoped to the class that DECLARES the
    property (a nested class's properties belong to that class). Deduplicated on
    ``(class, property)``; order follows document order.
    """
    results: List[Tuple[str, str, str]] = []
    seen: Set[Tuple[str, str]] = set()

    def record(class_name: Optional[str], prop: Optional[str], type_name: Optional[str]) -> None:
        if not class_name or not prop or not type_name:
            return
        if (class_name, prop) in seen:
            return
        seen.add((class_name, prop))
        results.append((class_name, prop, type_name))

    def simple_type(type_node: Optional[Any]) -> Optional[str]:
        # Raw text of ``Repo`` / ``Repo?``; generics and qualified names fail
        # the identifier test and are dropped.
        text = _kotlin_text(type_node, get_node_text_fn)
        text = text.rstrip("?") if text else None
        return text if text and text.isidentifier() else None

    def first_identifier(node: Any) -> Optional[str]:
        for child in node.children:
            if child.type == "identifier":
                return _kotlin_text(child, get_node_text_fn)
        return None

    def visit_class(class_node: Any) -> None:
        class_name = first_identifier(class_node)
        if not class_name:
            return
        for child in class_node.children:
            if child.type == _PRIMARY_CONSTRUCTOR:
                for params in child.children:
                    for param in params.children:
                        if param.type != _CLASS_PARAMETER:
                            continue
                        if not any(c.type in _PROPERTY_KEYWORDS for c in param.children):
                            continue
                        type_node = next(
                            (c for c in param.children if c.type in ("user_type", "nullable_type")),
                            None,
                        )
                        record(class_name, first_identifier(param), simple_type(type_node))
            elif child.type == _CLASS_BODY:
                # Only this class's OWN body members: a nested class's
                # properties live under its own class_body.
                for member in child.children:
                    if member.type == _PROPERTY_DECLARATION:
                        visit_property(class_name, member)

    def visit_property(class_name: str, prop_node: Any) -> None:
        name, type_name = extract_kotlin_assignment_type(prop_node, get_node_text_fn)
        text = type_name.rstrip("?") if type_name else None
        if text and text.isidentifier():
            record(class_name, name, text)

    # Explicit stack rather than recursion: a deeply nested file could exhaust
    # the interpreter's stack and drop every property-receiver edge in the file.
    stack = [root_node]
    while stack:
        current = stack.pop()
        if current.type in _CLASS_NODE_TYPES:
            visit_class(current)
        stack.extend(reversed(current.children))
    return results


def _kotlin_text(node: Optional[Any], get_node_text_fn: Callable[[Any], str]) -> Optional[str]:
    """Read one node's text, mapping the failure sentinel onto None."""
    if node is None:
        return None
    value = get_node_text_fn(node)
    if not value or value == "unknown":
        return None
    return value
