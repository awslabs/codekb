"""Kotlin-specific flow analysis support methods."""

from typing import Callable, Dict, List, Optional, Set, Tuple, Any

# tree-sitter-kotlin node types for class-property type extraction.
_CLASS_NODE_TYPES = frozenset({"class_declaration", "object_declaration"})
_CLASS_BODY = "class_body"
_PRIMARY_CONSTRUCTOR = "primary_constructor"
_CLASS_PARAMETERS = "class_parameters"
_CLASS_PARAMETER = "class_parameter"
_PROPERTY_DECLARATION = "property_declaration"
_VARIABLE_DECLARATION = "variable_declaration"
_USER_TYPE = "user_type"
_NULLABLE_TYPE = "nullable_type"
_CALL_EXPRESSION = "call_expression"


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


def extract_kotlin_property_types(
    root_node: Any, get_node_text_fn: Callable[[Any], str]
) -> List[Tuple[str, str, str]]:
    """Return ``(declaring_class, property_name, type_name)`` for every typed
    Kotlin property of a class.

    A Kotlin method routinely calls through a property — ``owners.findAll()`` or
    the ``this.owners.findAll()`` variant — but the call-graph resolver only
    knows a receiver's type for *local* variables. A property's type lives on
    the class, so without this the edge is dropped. This is the Kotlin
    counterpart of :func:`extract_java_field_types` and mirrors the
    Dart/TypeScript field mechanisms.

    Two declaration shapes declare a typed property:

    * a primary-constructor ``val``/``var`` parameter, which is a property of
      the class in Kotlin (``class OwnerController(private val owners: OwnerRepository)``);
    * a class-body ``property_declaration`` with a declared type
      (``val pets: PetRepository``) or an initializer naming its own type
      (``val pets = PetRepository()``).

    A bare constructor parameter without ``val``/``var`` is NOT a property and
    is skipped. Only a simple class type is reported; generics like
    ``List<Owner>`` name no single component and are deliberately skipped, as
    Java does, to keep resolution high-precision. Each triple is scoped to the
    class that DECLARES the property (one file may declare several classes,
    including nested ones). Deduplicated on ``(class, property)``; order
    follows document order.
    """
    results: List[Tuple[str, str, str]] = []
    seen: Set[Tuple[str, str]] = set()

    def record(
        class_name: Optional[str], property_name: Optional[str], type_node: Optional[Any]
    ) -> None:
        if not class_name or not property_name or type_node is None:
            return
        if (class_name, property_name) in seen:
            return
        type_name = _simple_kotlin_type(type_node, get_node_text_fn)
        if not type_name:
            return
        seen.add((class_name, property_name))
        results.append((class_name, property_name, type_name))

    def visit_class(class_node: Any) -> None:
        class_name = _kotlin_text(class_node.child_by_field_name("name"), get_node_text_fn)
        if not class_name:
            return
        # Primary-constructor properties.
        for child in class_node.children:
            if child.type != _PRIMARY_CONSTRUCTOR:
                continue
            for parameters in _children_of_type(child, _CLASS_PARAMETERS):
                for parameter in _children_of_type(parameters, _CLASS_PARAMETER):
                    # Only `val`/`var` makes the parameter a property.
                    if not any(member.type in ("val", "var") for member in parameter.children):
                        continue
                    record(
                        class_name,
                        _kotlin_text(
                            next(
                                (
                                    member
                                    for member in parameter.children
                                    if member.type == "identifier"
                                ),
                                None,
                            ),
                            get_node_text_fn,
                        ),
                        _declared_type(parameter),
                    )
        # Class-body properties. Only this class's OWN body: a nested class's
        # property lives under its own body node and is attributed when the
        # stack visits that class.
        body = next((child for child in class_node.children if child.type == _CLASS_BODY), None)
        if body is None:
            return
        for property_node in _children_of_type(body, _PROPERTY_DECLARATION):
            declaration = next(_children_of_type(property_node, _VARIABLE_DECLARATION), None)
            if declaration is None:
                continue
            property_name = _kotlin_text(
                next(
                    (member for member in declaration.children if member.type == "identifier"),
                    None,
                ),
                get_node_text_fn,
            )
            type_node = _declared_type(declaration)
            if type_node is None:
                # No declared type: `val pets = PetRepository()` names its own
                # type. A qualified constructor (`a.b.PetRepository()`) is not
                # a plain identifier and is skipped, as Java skips qualified
                # field types.
                initializer = next(_children_of_type(property_node, _CALL_EXPRESSION), None)
                if (
                    initializer is not None
                    and initializer.children
                    and initializer.children[0].type == "identifier"
                ):
                    type_node = initializer.children[0]
            record(class_name, property_name, type_node)

    # Explicit stack rather than recursion: a deeply nested file could exhaust
    # the interpreter's stack and drop every property-receiver edge in the file.
    stack = [root_node]
    while stack:
        current = stack.pop()
        if current.type in _CLASS_NODE_TYPES:
            visit_class(current)
        stack.extend(reversed(current.children))
    return results


def _simple_kotlin_type(type_node: Any, get_node_text_fn: Callable[[Any], str]) -> Optional[str]:
    """Return the simple class name a Kotlin type node declares, or None.

    ``Foo`` -> ``Foo``, ``Foo?`` -> ``Foo``, ``a.b.Foo`` -> ``Foo``. A generic
    type (``List<Foo>``) names no single component and returns None.
    """
    node = type_node
    # `nullable_type` wraps the user type: `Foo?` -> `user_type(Foo)`.
    if node is not None and node.type == _NULLABLE_TYPE:
        node = next((child for child in node.children if child.type == _USER_TYPE), None)
    if node is not None and node.type == "identifier":
        # An inferred type names its own constructor: `val pets = PetRepository()`.
        return _kotlin_text(node, get_node_text_fn)
    if node is None or node.type != _USER_TYPE:
        return None
    if any(child.type == "type_arguments" for child in node.children):
        return None
    text = _kotlin_text(node, get_node_text_fn)
    if not text:
        return None
    simple = text.split("<", 1)[0].rstrip("?").strip().rsplit(".", 1)[-1]
    return simple or None


def _declared_type(node: Any) -> Optional[Any]:
    """The ``user_type``/``nullable_type`` child of a declaration node, if any."""
    return next(
        (child for child in node.children if child.type in (_USER_TYPE, _NULLABLE_TYPE)),
        None,
    )


def _kotlin_text(node: Optional[Any], get_node_text_fn: Callable[[Any], str]) -> Optional[str]:
    """Read one node's text, mapping the failure sentinel onto None."""
    if node is None:
        return None
    value = get_node_text_fn(node)
    if not value or value == "unknown":
        return None
    return value


def _children_of_type(node: Any, type_name: str):
    """Yield node's direct children of one type."""
    return (child for child in node.children if child.type == type_name)
