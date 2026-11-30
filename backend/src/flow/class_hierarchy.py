"""Read the supertypes a type declaration names, straight from the syntax tree.

A bare call inside a class can reach a method of that class or of one of the
types it inherits from. Resolving such a call therefore needs the supertype
names, and the AST nodes that spell them differ per grammar. Each language gets
a small reader here instead of a second scan of the source text: the tree
already has the relation, and a regex over the file would miss or invent it.

Every reader returns ``(simple name, 1-based declaration line, supertype names)``
records in source order. Names are reduced to their last segment (``Admin::Greets``
and ``pkg.Greets<T>`` both become ``Greets``) because that is all the component
index can match; the caller resolves each name against the repository.
"""

from typing import Any, Callable, Dict, List, Tuple

# ``(name, line, supertype names)`` per declaration.
TypeHierarchyRecord = Tuple[str, int, List[str]]


def extract_type_hierarchy(
    language: str, root_node: Any, get_node_text: Callable[[Any], str]
) -> List[TypeHierarchyRecord]:
    """Return the declarations in ``root_node`` and the supertypes each names."""
    reader = _READERS.get(language)
    if reader is None:
        return []
    records: List[TypeHierarchyRecord] = []
    reader(root_node, get_node_text, records)
    return records


def _walk(node: Any, visit: Callable[[Any], None]) -> None:
    """Visit every node in the subtree, parents first."""
    visit(node)
    for child in node.children:
        _walk(child, visit)


def _text(node: Any, get_node_text: Callable[[Any], str]) -> str:
    text = get_node_text(node)
    return "" if text == "unknown" else text


def _declared_name(node: Any, name_node_types: Tuple[str, ...], get_node_text) -> str:
    """The declared name, preferring the grammar's ``name`` field.

    Reduced to its simple name so it matches ``Component.get_simple_name``: a
    Ruby ``class Admin::Users`` declares the component whose simple name is
    ``Users``.
    """
    name_node = node.child_by_field_name("name")
    if name_node is None:
        name_node = next((child for child in node.children if child.type in name_node_types), None)
    return _clean_type_name(_text(name_node, get_node_text)) if name_node is not None else ""


def _clean_type_name(text: str) -> str:
    """Reduce a written supertype to the simple name the component index keys on."""
    name = text.strip().rstrip("?").replace("::", ".")
    name = name.split("<", 1)[0].strip()
    name = _strip_array_suffix(name)
    return name.rsplit(".", 1)[-1].strip()


def _strip_array_suffix(name: str) -> str:
    while name.endswith("[]"):
        name = name[:-2].rstrip()
    return name


def _referenced_types(
    node: Any, type_node_types: Tuple[str, ...], get_node_text: Callable[[Any], str]
) -> List[str]:
    """Collect the type references below ``node``, in source order.

    Recursion stops at each type node so a generic's arguments are not reported
    as separate supertypes.
    """
    names: List[str] = []

    def collect(current: Any) -> None:
        if current.type in type_node_types:
            name = _clean_type_name(_text(current, get_node_text))
            if name:
                names.append(name)
            return
        for child in current.children:
            collect(child)

    collect(node)
    return names


# ── Java ─────────────────────────────────────────────────────────────────────

_JAVA_DECLARATIONS = (
    "class_declaration",
    "interface_declaration",
    "enum_declaration",
    "record_declaration",
)
_JAVA_BASE_CLAUSES = ("superclass", "super_interfaces", "extends_interfaces")
_JAVA_TYPE_NODES = ("type_identifier", "scoped_type_identifier", "generic_type")


def _read_java(root_node: Any, get_node_text, records: List[TypeHierarchyRecord]) -> None:
    def visit(node: Any) -> None:
        if node.type in _JAVA_DECLARATIONS:
            name = _declared_name(node, ("identifier",), get_node_text)
            if name:
                bases: List[str] = []
                for child in node.children:
                    if child.type in _JAVA_BASE_CLAUSES:
                        bases.extend(_referenced_types(child, _JAVA_TYPE_NODES, get_node_text))
                records.append((name, node.start_point[0] + 1, bases))

    _walk(root_node, visit)


# ── C# ───────────────────────────────────────────────────────────────────────

_CSHARP_DECLARATIONS = (
    "class_declaration",
    "interface_declaration",
    "struct_declaration",
    "record_declaration",
    "enum_declaration",
)
_CSHARP_TYPE_NODES = ("identifier", "qualified_name", "generic_name")


def _read_csharp(root_node: Any, get_node_text, records: List[TypeHierarchyRecord]) -> None:
    def visit(node: Any) -> None:
        if node.type in _CSHARP_DECLARATIONS:
            name = _declared_name(node, ("identifier",), get_node_text)
            if name:
                bases: List[str] = []
                for child in node.children:
                    if child.type == "base_list":
                        bases.extend(_referenced_types(child, _CSHARP_TYPE_NODES, get_node_text))
                records.append((name, node.start_point[0] + 1, bases))

    _walk(root_node, visit)


# ── Kotlin ───────────────────────────────────────────────────────────────────

_KOTLIN_DECLARATIONS = ("class_declaration", "object_declaration", "interface_declaration")


def _kotlin_delegated_types(node: Any, get_node_text) -> List[str]:
    """The supertypes of one ``delegation_specifiers`` node, in declared order.

    A base that is constructed (``Base()``) wraps its name in a
    ``constructor_invocation``; one used purely as a type sits directly in a
    ``user_type``.
    """
    names: List[str] = []

    def collect(current: Any) -> None:
        if current.type == "user_type":
            name = _clean_type_name(_text(current, get_node_text))
            if name:
                names.append(name)
            return
        for child in current.children:
            collect(child)

    collect(node)
    return names


def _read_kotlin(root_node: Any, get_node_text, records: List[TypeHierarchyRecord]) -> None:
    def visit(node: Any) -> None:
        if node.type in _KOTLIN_DECLARATIONS:
            name = _declared_name(node, ("identifier",), get_node_text)
            if name:
                bases: List[str] = []
                for child in node.children:
                    if child.type == "delegation_specifiers":
                        bases.extend(_kotlin_delegated_types(child, get_node_text))
                records.append((name, node.start_point[0] + 1, bases))

    _walk(root_node, visit)


# ── Dart ─────────────────────────────────────────────────────────────────────

_DART_DECLARATIONS = (
    "class_definition",
    "mixin_declaration",
    "extension_declaration",
    "enum_declaration",
)
_DART_TYPE_NODES = ("type_identifier", "scoped_identifier", "generic_type")


def _dart_inherited_types(node: Any, get_node_text) -> List[str]:
    """The types a Dart class inherits implementations from, most specific first.

    ``implements`` is left out on purpose: Dart does not inherit an
    implementation through it, so a bare call cannot reach a member that way.
    A ``with`` mixin overrides the extended class, so mixins come first.
    """
    extended: List[str] = []
    mixins: List[str] = []
    for child in node.children:
        if child.type == "mixins":
            mixins.extend(_referenced_types(child, _DART_TYPE_NODES, get_node_text))
        else:
            extended.extend(_referenced_types(child, _DART_TYPE_NODES, get_node_text))
    return list(reversed(mixins)) + extended


def _read_dart(root_node: Any, get_node_text, records: List[TypeHierarchyRecord]) -> None:
    def visit(node: Any) -> None:
        if node.type in _DART_DECLARATIONS:
            name = _declared_name(node, ("identifier",), get_node_text)
            if name:
                bases: List[str] = []
                for child in node.children:
                    if child.type == "superclass":
                        bases.extend(_dart_inherited_types(child, get_node_text))
                records.append((name, node.start_point[0] + 1, bases))

    _walk(root_node, visit)


# ── C++ ──────────────────────────────────────────────────────────────────────

_CPP_DECLARATIONS = ("class_specifier", "struct_specifier", "union_specifier")
_CPP_TYPE_NODES = (
    "type_identifier",
    "qualified_identifier",
    "scoped_type_identifier",
    "template_type",
)


def _read_cpp(root_node: Any, get_node_text, records: List[TypeHierarchyRecord]) -> None:
    def visit(node: Any) -> None:
        if node.type in _CPP_DECLARATIONS:
            name = _declared_name(node, ("type_identifier",), get_node_text)
            if name:
                bases: List[str] = []
                for child in node.children:
                    if child.type == "base_class_clause":
                        bases.extend(_referenced_types(child, _CPP_TYPE_NODES, get_node_text))
                records.append((name, node.start_point[0] + 1, bases))

    _walk(root_node, visit)


# ── Ruby ─────────────────────────────────────────────────────────────────────

_RUBY_DECLARATIONS = ("class", "module")


def _ruby_module_names(node: Any, get_node_text) -> List[str]:
    """Names in one ``include Mod``/``prepend Mod`` call, in argument order."""
    arguments = node.child_by_field_name("arguments")
    if arguments is None:
        return []
    names: List[str] = []
    for argument in arguments.named_children:
        if argument.type in ("constant", "scope_resolution"):
            name = _clean_type_name(_text(argument, get_node_text))
            if name:
                names.append(name)
    return names


def _ruby_bases(node: Any, get_node_text) -> List[str]:
    """The modules and superclass a Ruby declaration searches, in lookup order.

    Ruby searches a prepended module before the class, an included module after
    it, and the superclass last; a later ``prepend``/``include`` of the same kind
    is searched before an earlier one.
    """
    prepends: List[str] = []
    includes: List[str] = []
    for child in node.children:
        if child.type != "body_statement":
            continue
        for statement in child.named_children:
            if statement.type != "call" or statement.child_by_field_name("receiver") is not None:
                continue
            method = statement.child_by_field_name("method")
            if method is None:
                continue
            macro = _text(method, get_node_text)
            if macro == "prepend":
                prepends.extend(_ruby_module_names(statement, get_node_text))
            elif macro == "include":
                includes.extend(_ruby_module_names(statement, get_node_text))
    bases = list(reversed(prepends)) + list(reversed(includes))
    superclass = node.child_by_field_name("superclass")
    if superclass is not None:
        bases.extend(_referenced_types(superclass, ("constant", "scope_resolution"), get_node_text))
    return bases


def _read_ruby(root_node: Any, get_node_text, records: List[TypeHierarchyRecord]) -> None:
    def visit(node: Any) -> None:
        if node.type in _RUBY_DECLARATIONS:
            name = _declared_name(node, ("constant", "scope_resolution"), get_node_text)
            if name:
                records.append((name, node.start_point[0] + 1, _ruby_bases(node, get_node_text)))

    _walk(root_node, visit)


_READERS: Dict[str, Callable[[Any, Callable[[Any], str], List[TypeHierarchyRecord]], None]] = {
    "java": _read_java,
    "csharp": _read_csharp,
    "kotlin": _read_kotlin,
    "dart": _read_dart,
    "cpp": _read_cpp,
    "ruby": _read_ruby,
}
