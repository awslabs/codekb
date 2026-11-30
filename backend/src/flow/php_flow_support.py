"""PHP-specific flow analysis support methods.

These helpers feed the language-agnostic flow analyzer with the local type
information it needs to resolve method calls such as ``$obj->method()`` to a
concrete component. Variable names are normalised without the leading ``$`` and
class types are stripped of any namespace prefix so they match the call names
produced by :class:`~codekb.parsers.php_parser.PhpParser`.
"""

from typing import Dict, List, Optional, Tuple, Any


_FUNCTION_NODE_TYPES = ("function_definition", "method_declaration")
_PARAM_NODE_TYPES = ("simple_parameter", "property_promotion_parameter")


def _simple_type_name(text: Optional[str]) -> Optional[str]:
    """Strip a PHP namespace prefix (``Foo\\Bar`` -> ``Bar``)."""
    if not text or text == "unknown":
        return None
    return text.split("\\")[-1]


def _type_name_from_param(param_node: Any, get_node_text_fn) -> Optional[str]:
    """Extract a class type name from a parameter node, if it has one."""
    for child in param_node.children:
        if child.type == "named_type":
            for sub in child.children:
                if sub.type in ("name", "qualified_name"):
                    return _simple_type_name(get_node_text_fn(sub))
            return _simple_type_name(get_node_text_fn(child))
        if child.type == "optional_type":
            for sub in child.children:
                if sub.type == "named_type":
                    for inner in sub.children:
                        if inner.type in ("name", "qualified_name"):
                            return _simple_type_name(get_node_text_fn(inner))
    return None


def _variable_name_from_param(param_node: Any, get_node_text_fn) -> Optional[str]:
    """Extract the plain (no ``$``) variable name from a parameter node."""
    for child in param_node.children:
        if child.type == "variable_name":
            for sub in child.children:
                if sub.type == "name":
                    return get_node_text_fn(sub)
            text = get_node_text_fn(child)
            return text.lstrip("$") if text and text != "unknown" else None
    return None


def extract_php_parameter_types(
    node: Any, function_start_line: int, get_node_text_fn
) -> Dict[str, str]:
    """Extract parameter type annotations from a PHP function/method."""
    param_types: Dict[str, str] = {}

    if node.type in _FUNCTION_NODE_TYPES and node.start_point[0] == function_start_line:
        for child in node.children:
            if child.type != "formal_parameters":
                continue
            for param_child in child.children:
                if param_child.type in _PARAM_NODE_TYPES:
                    var_name = _variable_name_from_param(param_child, get_node_text_fn)
                    type_name = _type_name_from_param(param_child, get_node_text_fn)
                    if var_name and type_name:
                        param_types[var_name] = type_name
        return param_types

    for child in node.children:
        param_types.update(
            extract_php_parameter_types(child, function_start_line, get_node_text_fn)
        )

    return param_types


def extract_php_assignment_type(node: Any, get_node_text_fn) -> Tuple[Optional[str], Optional[str]]:
    """Extract ``(var_name, type_name)`` from a PHP ``$x = new Foo()`` assignment."""
    var_name: Optional[str] = None
    type_name: Optional[str] = None

    for child in node.children:
        if child.type == "variable_name":
            for sub in child.children:
                if sub.type == "name":
                    var_name = get_node_text_fn(sub)
                    break
            if var_name is None:
                text = get_node_text_fn(child)
                var_name = text.lstrip("$") if text and text != "unknown" else None
        elif child.type == "object_creation_expression":
            for sub in child.children:
                if sub.type in ("name", "qualified_name"):
                    type_name = _simple_type_name(get_node_text_fn(sub))
                    break

    return var_name, type_name


def get_php_parameter_names(node: Any, function_start_line: int, get_node_text_fn) -> List[str]:
    """Extract PHP parameter names (no ``$``) in declaration order."""
    param_names: List[str] = []

    if node.type in _FUNCTION_NODE_TYPES and node.start_point[0] == function_start_line:
        for child in node.children:
            if child.type != "formal_parameters":
                continue
            for param_child in child.children:
                if param_child.type in _PARAM_NODE_TYPES + ("variadic_parameter",):
                    name = _variable_name_from_param(param_child, get_node_text_fn)
                    if name:
                        param_names.append(name)
        if param_names:
            return param_names

    for child in node.children:
        result = get_php_parameter_names(child, function_start_line, get_node_text_fn)
        if result:
            return result

    return param_names


# ── Class hierarchy ─────────────────────────────────────────────────────────
# `$this->m()`, `self::m()` and `static::m()` are calls on the caller's own
# object, so the receiver's type is the class that holds the call site. PHP
# looks the method up on that class, then on the traits it uses (a trait's
# methods become the class's own), then on its parent classes. Those relations
# are on the declaration, not on the component, so they are read from the
# parsed tree here and handed back as plain names for the flow analyzer to
# resolve against the indexed components.

_PHP_TYPE_NODE_TYPES = frozenset(
    {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"}
)

_PHP_TYPE_BODY_NODE_TYPES = ("declaration_list", "enum_declaration_list")


def _declared_type_name(node: Any, get_node_text_fn) -> Optional[str]:
    """Return the declared name of a class/interface/trait/enum node."""
    for child in node.children:
        if child.type == "name":
            text = get_node_text_fn(child)
            return text if text and text != "unknown" else None
    return None


def _referenced_type_names(node: Any, get_node_text_fn) -> List[str]:
    """Return the type names referenced by an `extends`, `implements` or `use`."""
    names: List[str] = []
    for child in node.children:
        if child.type not in ("name", "qualified_name"):
            continue
        text = get_node_text_fn(child)
        if text and text != "unknown":
            names.append(text.lstrip("\\"))
    return names


def extract_php_type_hierarchy(
    root_node: Any, get_node_text_fn
) -> List[Tuple[str, int, List[str], List[str], List[str]]]:
    """Return the declared PHP types and the types each one inherits from.

    One record per declaration: ``(name, line, base_classes, interfaces,
    traits)``. ``line`` is 1-based and matches ``Component.line_number``, so a
    file that declares several types can have each record attached to its own
    component. ``base_classes`` are the names of an ``extends`` clause (a
    class's parent class, or an interface's parent interfaces), ``interfaces``
    are an ``implements`` clause, and ``traits`` are the ``use`` statements
    inside the type's body. Names keep their namespace qualifier when written
    with one; the caller resolves them.
    """
    records: List[Tuple[str, int, List[str], List[str], List[str]]] = []

    def visit(node: Any) -> None:
        if node.type in _PHP_TYPE_NODE_TYPES:
            name = _declared_type_name(node, get_node_text_fn)
            if name:
                base_classes: List[str] = []
                interfaces: List[str] = []
                traits: List[str] = []
                for child in node.children:
                    if child.type == "base_clause":
                        base_classes.extend(_referenced_type_names(child, get_node_text_fn))
                    elif child.type == "class_interface_clause":
                        interfaces.extend(_referenced_type_names(child, get_node_text_fn))
                    elif child.type in _PHP_TYPE_BODY_NODE_TYPES:
                        for member in child.children:
                            if member.type == "use_declaration":
                                traits.extend(_referenced_type_names(member, get_node_text_fn))
                records.append((name, node.start_point[0] + 1, base_classes, interfaces, traits))
            # PHP has no nested types: the body holds members only.
            return
        for child in node.children:
            visit(child)

    visit(root_node)
    return records
