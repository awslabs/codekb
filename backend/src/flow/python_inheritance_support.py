"""Python class inheritance, resolved into base -> subclass relationships.

``build_call_graph`` keeps only functions and methods as call-graph nodes, and
its consumers (call depths, execution traces, the persisted ``_call_graph``
2-tuples) depend on that shape. A class inheriting from a base is a different
relationship: no call happens, yet a change to the base changes every subclass,
so ``analyze_dependencies`` must still report it. This module answers the
separate question "which repository classes does each class directly inherit
from?" so that relationship can be merged into dependency analysis without
widening the call graph.

The bases are read from the ``superclasses`` node of each class definition in
the parsed syntax tree — never from the class signature text — and every base
name is resolved through the defining file's own scope and import statements.
Resolution is deliberately conservative: a builtin or third-party base, a name
bound to more than one repository class, and a name whose import cannot be
followed produce no edge rather than a guess.

Only Python is covered; the other parsers do not expose their base lists.
"""

from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from ..core.models import Component, ComponentType

_PYTHON = "python"

# Nodes whose bodies are their own namespace. Imports inside them are not
# module-level bindings, so a base name in another class must not see them.
_NAMESPACE_NODES = frozenset({"class_definition", "function_definition", "lambda"})

# Re-export chains are short in practice (a package ``__init__`` forwarding to
# one module). The bound stops a cyclic re-export from recursing forever.
_MAX_REEXPORT_HOPS = 8


def _node_text(node: Any) -> str:
    """Return a node's source text with the whitespace Python allows around dots removed."""
    text = node.text.decode("utf-8", errors="replace")
    return ".".join(part.strip() for part in text.split("."))


def python_class_bases(
    components: List[Component], tree_for: Callable[[Path], Optional[Any]]
) -> Dict[str, List[str]]:
    """Map each Python class id to the ids of the repository classes it inherits from.

    Args:
        components: Every component in the analysis, in any language. Only Python
            classes contribute, so the caller can pass the same list it builds
            the call graph from.
        tree_for: Returns the parsed syntax tree for a file path, or ``None`` when
            the file cannot be parsed. The caller owns the tree cache.

    Returns:
        ``{subclass_id: [base_id, ...]}`` in source order, with duplicates
        removed. Classes whose bases are all external have no entry.
    """
    index = _PythonClassIndex(components, tree_for)
    bases_by_class: Dict[str, List[str]] = {}

    for class_component in index.class_components:
        superclasses = index.superclasses_node(class_component)
        if superclasses is None:
            continue

        bases: List[str] = []
        for base_node in superclasses.named_children:
            base_id = index.resolve_base(base_node, class_component)
            if base_id is not None and base_id != class_component.id and base_id not in bases:
                bases.append(base_id)

        if bases:
            bases_by_class[class_component.id] = bases

    return bases_by_class


class _FileImports:
    """The module-level names a Python file binds through its imports."""

    def __init__(self) -> None:
        # Full dotted module paths bound by ``import a.b`` / ``import a.b as x``.
        self.modules: Set[str] = set()
        # ``import a.b as x`` binds ``x`` to the module ``a.b``.
        self.aliases: Dict[str, str] = {}
        # ``from a.b import C [as D]`` binds ``D`` to a member of ``a.b``:
        # (line, relative level, dotted module, member name).
        self.from_names: Dict[str, Tuple[int, int, str, str]] = {}


class _PythonClassIndex:
    """Locate Python class definitions and resolve base names against them."""

    def __init__(
        self,
        components: List[Component],
        tree_for: Callable[[Path], Optional[Any]],
    ) -> None:
        self._tree_for = tree_for
        self._by_id: Dict[str, Component] = {comp.id: comp for comp in components}
        # file -> simple name -> class components defined in that file.
        self._classes_by_file: Dict[Path, Dict[str, List[Component]]] = {}
        self.class_components: List[Component] = []
        self._module_map: Dict[str, List[Path]] = {}
        self._package_map: Dict[str, List[Path]] = {}
        self._module_files: Set[Path] = set()
        self._imports: Dict[Path, _FileImports] = {}
        self._superclasses: Dict[Path, Dict[Tuple[str, int], Any]] = {}

        for comp in components:
            if comp.language != _PYTHON:
                continue
            if comp.type == ComponentType.CLASS:
                file_classes = self._classes_by_file.setdefault(comp.file_path, {})
                file_classes.setdefault(comp.get_simple_name(), []).append(comp)
                self.class_components.append(comp)

        if not self.class_components:
            return

        # A module can only satisfy a base name if it defines a class, so the
        # module index is limited to files that produced class components. A
        # class re-exported through a file with no components (typically an
        # import-only ``__init__.py``) is therefore not followed; no edge is
        # invented for it.
        self._module_files = {comp.file_path for comp in self.class_components}
        # Dotted suffix -> analyzed files, so an absolute import can be matched
        # without knowing the repository root. ``shop/base.py`` is reachable as
        # ``shop.base`` and as the tail ``base`` from any deeper directory.
        for file_path in self._module_files:
            parts = file_path.parts
            directories = parts[:-1]
            if file_path.name == "__init__.py":
                for depth in range(1, len(directories) + 1):
                    key = "/".join(directories[-depth:])
                    self._package_map.setdefault(key, []).append(file_path)
            else:
                for depth in range(1, len(directories) + 1):
                    key = "/".join(directories[-depth:] + (file_path.name,))
                    self._module_map.setdefault(key, []).append(file_path)

    # ── syntax tree access ──────────────────────────────────────────────

    def superclasses_node(self, class_component: Component) -> Optional[Any]:
        """Return the ``(base, ...)`` argument list of a class, matched by name and line."""
        file_path = class_component.file_path
        definitions = self._superclasses.get(file_path)
        if definitions is None:
            definitions = {}
            tree = self._tree_for(file_path)
            if tree is not None:
                for node in _class_definitions(tree):
                    name_node = node.child_by_field_name("name")
                    if name_node is None:
                        continue
                    key = (_node_text(name_node), node.start_point[0])
                    definitions[key] = node.child_by_field_name("superclasses")
            self._superclasses[file_path] = definitions

        return definitions.get((class_component.get_simple_name(), class_component.line_number - 1))

    def resolve_base(self, base_node: Any, subclass: Component) -> Optional[str]:
        """Resolve one base expression to a repository class id, or ``None``.

        Handles the three base forms that can name a class: a bare name, a dotted
        attribute path, and a subscripted generic (``Generic[T]``), which is
        unwrapped to its value. Keywords such as ``metaclass=`` are not bases.
        """
        node = _base_expression(base_node)
        if node is None:
            return None
        if node.type == "identifier":
            return self._resolve_name(_node_text(node), subclass)
        return self._resolve_path(_node_text(node).split("."), subclass)

    # ── scope and import resolution ─────────────────────────────────────

    def _imports_for(self, file_path: Path) -> _FileImports:
        imports = self._imports.get(file_path)
        if imports is None:
            imports = _FileImports()
            tree = self._tree_for(file_path)
            if tree is not None:
                _collect_imports(tree, imports)
            self._imports[file_path] = imports
        return imports

    def _enclosing_scopes(self, component: Component) -> List[Optional[str]]:
        """Scopes that can bind a base name, innermost first, ending with the module.

        A class statement's base list is evaluated in the block that contains it,
        so the immediate enclosing class body is visible (``class Outer`` holding
        ``class Base`` and ``class Sub(Base)``). Class bodies further out are not:
        a nested class body does not see its grandparent's namespace. Enclosing
        function and method bodies are visible all the way out, because a class
        body can close over their locals; a class body above one of those is not.
        """
        scopes: List[Optional[str]] = []
        seen: Set[str] = set()

        parent_id = component.parent_component
        if parent_id:
            scopes.append(parent_id)
            seen.add(parent_id)
            parent = self._by_id.get(parent_id)
            ancestor_id = parent.parent_component if parent else None
            while ancestor_id and ancestor_id not in seen:
                ancestor = self._by_id.get(ancestor_id)
                if ancestor is None or ancestor.type not in (
                    ComponentType.FUNCTION,
                    ComponentType.METHOD,
                ):
                    break
                seen.add(ancestor_id)
                scopes.append(ancestor_id)
                ancestor_id = ancestor.parent_component

        scopes.append(None)
        return scopes

    def _local_binding(
        self,
        file_path: Path,
        name: str,
        before_line: int,
        scopes: Iterable[Optional[str]],
    ) -> Optional[Tuple[int, str]]:
        """Latest class of that name in the first enclosing scope that binds it."""
        file_classes = self._classes_by_file.get(file_path, {})
        candidates = file_classes.get(name, [])
        for scope in scopes:
            in_scope = [
                comp
                for comp in candidates
                if comp.parent_component == scope and comp.line_number < before_line
            ]
            if not in_scope:
                continue
            latest_line = max(comp.line_number for comp in in_scope)
            latest = [comp for comp in in_scope if comp.line_number == latest_line]
            # Two definitions on one line cannot both bind the name.
            return (latest_line, latest[0].id) if len(latest) == 1 else None
        return None

    def _resolve_name(self, name: str, subclass: Component) -> Optional[str]:
        """Resolve a bare base name as Python would: enclosing scope, then module."""
        file_path = subclass.file_path
        before_line = subclass.line_number
        scopes = self._enclosing_scopes(subclass)

        # An enclosing class body or function holds the name first.
        inner = self._local_binding(file_path, name, before_line, scopes[:-1])
        if inner is not None:
            return inner[1]

        # At module level, a definition and an import can both bind the name.
        # Whichever statement ran last is the class the base expression sees.
        module_local = self._local_binding(file_path, name, before_line, [None])
        imported = self._imports_for(file_path).from_names.get(name)
        module_import = imported if imported is not None and imported[0] < before_line else None

        if module_local is not None and module_import is not None:
            if module_local[0] == module_import[0]:
                return None
            if module_local[0] > module_import[0]:
                return module_local[1]
            return self._resolve_from(module_import, file_path, set())

        if module_local is not None:
            return module_local[1]
        if module_import is not None:
            return self._resolve_from(module_import, file_path, set())
        return None

    def _resolve_path(self, parts: List[str], subclass: Component) -> Optional[str]:
        """Resolve a dotted base such as ``Outer.Base`` or ``pkg.module.Base``."""
        if not parts or any(not part for part in parts):
            return None

        # A chain of class attributes: ``Outer.Base``, ``module.Outer.Base``.
        current = self._resolve_name(parts[0], subclass)
        if current is not None:
            for segment in parts[1:]:
                current = self._nested_class(current, segment)
                if current is None:
                    break
            else:
                return current

        # Otherwise everything before the last dot names a module.
        module_file = self._module_for_path(parts[:-1], subclass.file_path)
        if module_file is None:
            return None
        return self._class_in_module(module_file, parts[-1], set())

    def _nested_class(self, parent_id: str, name: str) -> Optional[str]:
        parent = self._by_id.get(parent_id)
        if parent is None:
            return None
        file_classes = self._classes_by_file.get(parent.file_path, {})
        candidates = [
            comp for comp in file_classes.get(name, []) if comp.parent_component == parent_id
        ]
        return candidates[0].id if len(candidates) == 1 else None

    def _module_for_path(self, module_parts: List[str], from_file: Path) -> Optional[Path]:
        """Resolve the module prefix of a dotted base in the importing file's namespace."""
        if not module_parts:
            return None
        imports = self._imports_for(from_file)
        first = module_parts[0]

        alias_target = imports.aliases.get(first)
        if alias_target:
            return self._resolve_module(".".join([alias_target] + module_parts[1:]), 0, from_file)

        dotted = ".".join(module_parts)
        # ``import a.b`` binds ``a`` too, so ``a.Class`` may still be the module a.
        if dotted in imports.modules or any(
            module.startswith(dotted + ".") for module in imports.modules
        ):
            return self._resolve_module(dotted, 0, from_file)

        # ``from a import b`` binds ``b`` to whatever ``a.b`` is; it is a module
        # here because the base path continues through it.
        imported = imports.from_names.get(first)
        if imported is not None:
            _, level, module, member = imported
            suffix = ".".join(([member] if member else []) + module_parts[1:])
            target = f"{module}.{suffix}" if module and suffix else module or suffix
            return self._resolve_module(target, level, from_file)

        return None

    def _resolve_module(self, dotted: str, level: int, from_file: Path) -> Optional[Path]:
        """Return the analyzed file for a module reference, or ``None`` if ambiguous/absent."""
        if level > 0:
            directory = from_file.parent
            for _ in range(level - 1):
                directory = directory.parent
            target = directory.joinpath(*dotted.split(".")) if dotted else directory
            package_init = target / "__init__.py"
            if package_init in self._module_files:
                return package_init
            module_file = Path(f"{target}.py")
            return module_file if module_file in self._module_files else None

        if not dotted:
            return None
        key = dotted.replace(".", "/")
        packages = self._package_map.get(key, [])
        if len(packages) == 1:
            return packages[0]
        if packages:
            return None
        modules = self._module_map.get(f"{key}.py", [])
        return modules[0] if len(modules) == 1 else None

    def _resolve_from(
        self,
        binding: Tuple[int, int, str, str],
        from_file: Path,
        seen: Set[Tuple[Path, str]],
        hops: int = 0,
    ) -> Optional[str]:
        """Resolve a ``from module import name`` binding to the class it imports."""
        _, level, module, member = binding
        module_file = self._resolve_module(module, level, from_file)
        if module_file is None:
            return None
        return self._class_in_module(module_file, member, seen, hops)

    def _class_in_module(
        self,
        file_path: Path,
        name: str,
        seen: Set[Tuple[Path, str]],
        hops: int = 0,
    ) -> Optional[str]:
        """Find the class a module exposes as ``name``, following its own re-exports."""
        key = (file_path, name)
        if key in seen or hops > _MAX_REEXPORT_HOPS:
            return None
        seen.add(key)

        file_classes = self._classes_by_file.get(file_path, {})
        module_level = [
            comp for comp in file_classes.get(name, []) if comp.parent_component is None
        ]
        if module_level:
            latest_line = max(comp.line_number for comp in module_level)
            latest = [comp for comp in module_level if comp.line_number == latest_line]
            return latest[0].id if len(latest) == 1 else None

        reexport = self._imports_for(file_path).from_names.get(name)
        if reexport is None:
            return None
        return self._resolve_from(reexport, file_path, seen, hops + 1)


def _class_definitions(tree: Any) -> Iterable[Any]:
    """Yield every ``class_definition`` node, including nested and decorated ones."""
    stack = [tree]
    while stack:
        node = stack.pop()
        if node.type == "class_definition":
            yield node
        stack.extend(node.named_children)


def _base_expression(node: Any) -> Optional[Any]:
    """Return the expression a base entry stands for, unwrapping wrappers.

    ``class Pools(Pool, Generic[T], (Mixin))`` passes ``Pool``, ``Generic`` and
    ``Mixin``; a keyword entry such as ``metaclass=Meta`` names no base.
    """
    while node is not None and node.type in ("subscript", "parenthesized_expression"):
        if node.type == "subscript":
            node = node.child_by_field_name("value")
        else:
            named = node.named_children
            node = named[0] if len(named) == 1 else None
    if node is not None and node.type in ("identifier", "attribute"):
        return node
    return None


def _collect_imports(node: Any, imports: _FileImports) -> None:
    """Record the module-level imports of a file, skipping imports inside classes and functions."""
    # Pop from a reversed push so statements are visited in document order;
    # when a module binds the same name twice, the last binding must win.
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in _NAMESPACE_NODES:
            continue
        if current.type == "import_statement":
            _collect_import_statement(current, imports)
            continue
        if current.type == "import_from_statement":
            _collect_import_from_statement(current, imports)
            continue
        stack.extend(reversed(current.named_children))


def _collect_import_statement(node: Any, imports: _FileImports) -> None:
    """Record ``import a.b`` and ``import a.b as x``."""
    for item in node.named_children:
        if item.type == "aliased_import":
            name_node = item.child_by_field_name("name")
            alias_node = item.child_by_field_name("alias")
            if name_node is None:
                continue
            dotted = _node_text(name_node)
            imports.modules.add(dotted)
            if alias_node is not None:
                imports.aliases[_node_text(alias_node)] = dotted
        elif item.type == "dotted_name":
            imports.modules.add(_node_text(item))


def _collect_import_from_statement(node: Any, imports: _FileImports) -> None:
    """Record ``from a.b import C [as D]`` bindings with their line numbers."""
    module_node = node.child_by_field_name("module_name")
    level, module = _module_reference(module_node)
    line = node.start_point[0] + 1

    for item in node.named_children:
        if module_node is not None and item.byte_range == module_node.byte_range:
            continue
        if item.type == "aliased_import":
            member_node = item.child_by_field_name("name")
            alias_node = item.child_by_field_name("alias")
            if member_node is None or alias_node is None:
                continue
            member = _node_text(member_node)
            bound = _node_text(alias_node)
        elif item.type == "dotted_name":
            member = _node_text(item)
            bound = member.rsplit(".", 1)[-1]
        else:
            # ``from a import *`` exports an unknowable set of names; resolving a
            # base through it would be a guess.
            continue
        imports.from_names[bound] = (line, level, module, member)


def _module_reference(module_node: Any) -> Tuple[int, str]:
    """Return ``(relative level, dotted module)`` for a from-import's module node."""
    if module_node is None:
        return 0, ""
    if module_node.type == "relative_import":
        prefix_node = next(
            (child for child in module_node.named_children if child.type == "import_prefix"),
            None,
        )
        level = len(_node_text(prefix_node)) if prefix_node is not None else 1
        dotted_node = next(
            (child for child in module_node.named_children if child.type == "dotted_name"),
            None,
        )
        return level, _node_text(dotted_node) if dotted_node is not None else ""
    return 0, _node_text(module_node)
