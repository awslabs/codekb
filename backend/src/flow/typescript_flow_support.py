"""TypeScript flow-support: the class-field type information the call-graph
resolver needs for a field receiver.

A method body routinely calls through a class field — ``this.svc.update()`` —
but the resolver only knows a receiver's type for *local* variables. A field's
type lives on the class, not in the method, so without this module the edge is
dropped and the component's trace flow comes back empty.

Two TypeScript forms declare a typed field:

  class C {
    private readonly svc: Svc;                 // field definition
    constructor(private readonly dep: Dep) {}  // constructor PARAMETER PROPERTY
  }

A constructor parameter becomes a field only when it carries an accessibility
modifier (``public``/``private``/``protected``) or ``readonly`` — a bare
parameter is just a parameter. Both forms are returned here as
``(declaring_class, field_name, type_name)`` triples so a receiver key can be
scoped to methods of the class that DECLARES the field (one file may declare
several classes). Only a simple class type (a ``type_identifier``) is reported;
``string`` and generics like ``Promise<Checkout>`` name no single component and
are deliberately skipped to keep resolution high-precision.

Plain JavaScript has no type annotations, so this returns nothing for ``.js``
files — that case (``this.x = new Foo()`` in the constructor) is a separate,
assignment-based mechanism.
"""

from typing import Any, Callable, List, Optional, Set, Tuple

NodeTextFn = Callable[[Any], str]

# tree-sitter-typescript node types.
_CLASS_NODE_TYPES = frozenset({"class_declaration", "class"})
_CLASS_BODY = "class_body"
_CLASS_NAME = "type_identifier"
_FIELD_DEFINITION = "public_field_definition"
_METHOD = "method_definition"
_PROPERTY_ID = "property_identifier"
_FORMAL_PARAMETERS = "formal_parameters"
_PARAMETER_NODE_TYPES = frozenset({"required_parameter", "optional_parameter"})
# Presence of either marks a constructor parameter as a field (parameter property).
_FIELD_MODIFIERS = frozenset({"accessibility_modifier", "readonly"})
_TYPE_ANNOTATION = "type_annotation"
_SIMPLE_TYPE = "type_identifier"

# tree-sitter-typescript and tree-sitter-javascript class-declaration nodes.
# The declaration's name is a `type_identifier` in TypeScript and an
# `identifier` in JavaScript; the base class hangs off a `class_heritage`
# child, wrapped in an `extends_clause` by the TypeScript grammar.
_CLASS_DECLARATION = "class_declaration"
_CLASS_HERITAGE = "class_heritage"
_EXTENDS_CLAUSE = "extends_clause"
_CLASS_DECLARATION_NAME_TYPES = frozenset({"type_identifier", "identifier"})
_IDENTIFIER = "identifier"


def extract_typescript_field_types(
    root_node: Any, get_node_text_fn: NodeTextFn
) -> List[Tuple[str, str, str]]:
    """Return ``(declaring_class, field_name, type_name)`` for every typed field.

    Covers both class field definitions and constructor parameter properties.
    Deduplicated on ``(class, field)`` so a field annotated once is not reported
    twice. Order follows document order.
    """
    results: List[Tuple[str, str, str]] = []
    seen: Set[Tuple[str, str]] = set()

    def record(class_name: str, field: Optional[str], type_name: Optional[str]) -> None:
        if not field or not type_name:
            return
        if (class_name, field) in seen:
            return
        seen.add((class_name, field))
        results.append((class_name, field, type_name))

    def visit_class(class_node: Any) -> None:
        class_name = _first_child_text(class_node, _CLASS_NAME, get_node_text_fn)
        body = _first_child_of_type(class_node, _CLASS_BODY)
        if not class_name or body is None:
            return
        for member in body.children:
            if member.type == _FIELD_DEFINITION:
                record(
                    class_name,
                    _first_child_text(member, _PROPERTY_ID, get_node_text_fn),
                    _annotation_type(member, get_node_text_fn),
                )
            elif member.type == _METHOD and _method_name(member, get_node_text_fn) == "constructor":
                params = _first_child_of_type(member, _FORMAL_PARAMETERS)
                if params is None:
                    continue
                for param in params.children:
                    if param.type not in _PARAMETER_NODE_TYPES:
                        continue
                    # A parameter declares a field only if it carries a modifier.
                    if not any(c.type in _FIELD_MODIFIERS for c in param.children):
                        continue
                    record(
                        class_name,
                        _first_child_text(param, "identifier", get_node_text_fn),
                        _annotation_type(param, get_node_text_fn),
                    )

    # Explicit stack rather than recursion: a deeply nested module could exhaust
    # the interpreter's stack and drop every field-receiver edge in the file.
    stack = [root_node]
    while stack:
        current = stack.pop()
        if current.type in _CLASS_NODE_TYPES:
            visit_class(current)
        stack.extend(reversed(current.children))
    return results


# ── Class hierarchy ─────────────────────────────────────────────────────────
# ``this.m()`` is a call on the caller's own object, so the receiver's type is
# the class that holds the call site, then its parent classes. Those relations
# are on the declaration, not on the component, so they are read from the
# parsed tree here and handed back as plain names for the flow analyzer to
# resolve against the indexed components.


def extract_typescript_class_extends(
    root_node: Any, get_node_text_fn: NodeTextFn
) -> List[Tuple[str, int, str]]:
    """Return ``(class_name, line, base_class_name)`` for every class with a base.

    ``line`` is 1-based and matches ``Component.line_number``, so a file that
    declares several classes can have each record attached to its own
    component. The base is reported only when the ``extends`` clause is a
    single identifier (``class A extends B``); a mixin call, a parenthesized
    expression, or a namespaced name (``ns.Base``) names no class the caller
    can be sure of, so it is left out and the resolver stops the chain there.
    """
    results: List[Tuple[str, int, str]] = []

    # Explicit stack rather than recursion, as in extract_typescript_field_types.
    stack = [root_node]
    while stack:
        node = stack.pop()
        if node.type == _CLASS_DECLARATION:
            name = _first_child_text_of_types(node, _CLASS_DECLARATION_NAME_TYPES, get_node_text_fn)
            base_name = _simple_base_class_name(node, get_node_text_fn)
            if name and base_name:
                results.append((name, node.start_point[0] + 1, base_name))
        stack.extend(reversed(node.children))
    return results


# ── internals ───────────────────────────────────────────────────────────────


def _simple_base_class_name(class_node: Any, get_node_text_fn: NodeTextFn) -> Optional[str]:
    """Return the identifier a class's ``extends`` clause names, if it is one."""
    heritage = _first_child_of_type(class_node, _CLASS_HERITAGE)
    if heritage is None:
        return None
    # TypeScript wraps the base in an `extends_clause`; JavaScript's grammar
    # hangs the identifier straight off `class_heritage`.
    clause = _first_child_of_type(heritage, _EXTENDS_CLAUSE)
    if clause is None:
        clause = heritage
    return _first_child_text(clause, _IDENTIFIER, get_node_text_fn)


def _first_child_text_of_types(
    node: Any, type_names: frozenset, get_node_text_fn: NodeTextFn
) -> Optional[str]:
    for child in node.children:
        if child.type in type_names:
            return _text(child, get_node_text_fn)
    return None


def _text(node: Optional[Any], get_node_text_fn: NodeTextFn) -> Optional[str]:
    """Read one node's text, mapping the failure sentinel onto None."""
    if node is None:
        return None
    value = get_node_text_fn(node)
    if not value or value == "unknown":
        return None
    return value


def _first_child_of_type(node: Any, type_name: str) -> Optional[Any]:
    for child in node.children:
        if child.type == type_name:
            return child
    return None


def _first_child_text(
    node: Any, type_name: str, get_node_text_fn: NodeTextFn
) -> Optional[str]:
    return _text(_first_child_of_type(node, type_name), get_node_text_fn)


def _method_name(method_node: Any, get_node_text_fn: NodeTextFn) -> Optional[str]:
    return _first_child_text(method_node, _PROPERTY_ID, get_node_text_fn)


def _annotation_type(node: Any, get_node_text_fn: NodeTextFn) -> Optional[str]:
    """Return the simple class type named by the node's ``type_annotation``.

    None when the member has no annotation or the annotation is not a plain
    class name (``string``, a union, or a generic like ``Promise<Checkout>``) —
    those name no single component to route to.
    """
    annotation = _first_child_of_type(node, _TYPE_ANNOTATION)
    if annotation is None:
        return None
    return _first_child_text(annotation, _SIMPLE_TYPE, get_node_text_fn)
