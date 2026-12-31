"""Resolve Go calls to a function of another package (``store.Open()``).

A Go call into another package names the package, not the file the function
lives in, so neither the component ids nor any ``Type.method`` key matches it.
This index decides such a call from the file's imports: the import gives the
package's import path, the nearest ``go.mod`` turns an import path inside the
module into a directory, and the function is looked up by name in that
directory.

When the qualifier of a call is an imported package, the import alone decides
the target. A call with no certain target gets no edge: an import from outside
the module, a directory that belongs to a nested module, a name declared in
more than one file, or a function of a build-constrained file called from a
file without the same constraint. A qualifier that a parameter, type parameter
or local declaration in scope at the call redefines is left to the other
resolvers.
"""

import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from ..core.models import Component, ComponentType

_MODULE_RE = re.compile(r'^\s*module\s+"?([^\s"]+)"?', re.MULTILINE)
_MAJOR_VERSION_RE = re.compile(r"v\d+")
# `//go:build` or the older `// +build`.
_CONSTRAINT_RE = re.compile(r"//\s*(go:build|\+build)\s")

# File name endings that limit a Go file to one platform (see go/build).
_GOOS = frozenset(
    "aix android darwin dragonfly freebsd hurd illumos ios js linux nacl netbsd "
    "openbsd plan9 solaris wasip1 windows zos".split()
)
_GOARCH = frozenset(
    "386 amd64 amd64p32 arm armbe arm64 arm64be loong64 mips mipsle mips64 mips64le "
    "mips64p32 mips64p32le ppc ppc64 ppc64le riscv riscv64 s390 s390x sparc sparc64 "
    "wasm".split()
)


class GoPackageCalls:
    """Top-level Go functions by package directory, matched to ``pkg.Func`` calls."""

    def __init__(
        self,
        components: List[Component],
        syntax_tree_of: Callable[[Component], Any],
    ) -> None:
        # Indexed on the first Go call, so a space without Go costs no pass.
        self._components = components
        self._syntax_tree_of = syntax_tree_of
        self._go_components: Optional[Dict[str, Component]] = None
        self._functions: Dict[Tuple[Path, str], List[Component]] = defaultdict(list)
        # One component per file of a directory, to read the package clauses.
        self._files_in_dir: Dict[Path, Dict[str, Component]] = defaultdict(dict)
        self._imports: Dict[Path, List[Tuple[Optional[str], str]]] = {}
        self._modules: Dict[Path, Optional[Tuple[Path, str]]] = {}
        self._package_names: Dict[Path, Optional[str]] = {}
        # What one syntax node declares, by (file, start, end, node type).
        self._declared: Dict[Tuple[Path, int, int, str], Dict[str, int]] = {}
        self._constraints: Dict[Path, Tuple[str, ...]] = {}

    def _index(self) -> Dict[str, Component]:
        if self._go_components is None:
            self._go_components = {}
            for comp in self._components:
                if comp.language != "go":
                    continue
                self._go_components[comp.id] = comp
                if (
                    comp.type == ComponentType.FUNCTION
                    and not comp.parent_component
                    # Functions of _test.go files cannot be imported, and the Go
                    # tool ignores files whose name starts with `_` or `.`.
                    and not Path(comp.file_path).name.endswith("_test.go")
                    and not Path(comp.file_path).name.startswith(("_", "."))
                ):
                    directory = Path(comp.file_path).parent
                    self._functions[(directory, comp.get_simple_name())].append(comp)
                    self._files_in_dir[directory].setdefault(comp.file_path, comp)
        return self._go_components

    def resolve(self, call_name: str, caller_id: str, call_node: Any) -> Tuple[bool, Optional[str]]:
        """Decide a ``pkg.Func`` call from the caller file's imports.

        Returns ``(False, None)`` when the qualifier is not an imported package
        (or the module is unknown), so the other resolvers apply. Returns
        ``(True, target)`` when it is one; ``target`` is None when the function
        cannot be named with certainty.
        """
        if call_name.count(".") != 1:
            return False, None
        caller = self._index().get(caller_id)
        if caller is None:
            return False, None
        qualifier, name = call_name.split(".")
        caller_file = Path(caller.file_path)
        module = self._module_of(caller_file.parent)
        if module is None:
            return False, None
        imported, directory = self._import_named(qualifier, caller, module)
        if not imported or self._is_shadowed(caller_file, qualifier, call_node):
            return False, None
        if directory is None:
            return True, None
        # A function of a constrained file exists only in some builds.
        shared = ((), self._constraint_of(caller))
        candidates = [
            comp
            for comp in self._functions.get((directory, name), [])
            if self._constraint_of(comp) in shared and self._clause_of(comp) != "main"
        ]
        return True, candidates[0].id if len(candidates) == 1 else None

    def _import_named(
        self, qualifier: str, caller: Component, module: Tuple[Path, str]
    ) -> Tuple[bool, Optional[Path]]:
        """Whether an import goes by ``qualifier``, and its directory in the module.

        Aliases and package clauses are read first. A name guessed from an import
        path counts only when none of those matches.
        """
        guessed: List[Optional[Path]] = []
        for alias, import_path in self._imports_of(caller):
            directory = self._directory_of(import_path, *module)
            # Without an alias the qualifier is the package's own name, which
            # need not match the last element of the import path.
            package = alias or (self._package_name(directory) if directory else None)
            if package == qualifier:
                return True, directory
            if package is None and qualifier in _guessed_package_names(import_path):
                guessed.append(directory)
        return (True, guessed[0]) if guessed else (False, None)

    def is_go(self, component_id: str) -> bool:
        """Whether a component id is one of the indexed Go components."""
        return component_id in self._index()

    def _is_shadowed(self, caller_file: Path, name: str, node: Any) -> bool:
        """Whether a local declaration of ``name`` is in scope at ``node``.

        Follows Go's block scoping: parameters and type parameters cover their
        function, a local declaration covers what follows it in its block.
        """
        while node.parent is not None and node.parent.type != "source_file":
            scope = node.parent
            key = (caller_file, scope.start_byte, scope.end_byte, scope.type)
            if key not in self._declared:
                self._declared[key] = _declarations_in(scope)
            end = self._declared[key].get(name)
            if end is not None and end <= node.start_byte:
                return True
            # `switch x := v.(type)` declares x in each case, not in `v`.
            if node.type in ("type_case", "default_case"):
                alias = scope.child_by_field_name("alias")
                if alias is not None and name in map(_text, alias.named_children):
                    return True
            node = scope
        return False

    def _constraint_of(self, comp: Component) -> Tuple[str, ...]:
        """What limits the file of ``comp`` to some builds: its name ending, its
        constraint comments and cgo. Empty for a file that is part of every build.
        """
        path = Path(comp.file_path)
        if path not in self._constraints:
            # As go/build does: the platform is named before the first dot.
            parts = path.name.split(".", 1)[0].split("_")[1:]
            if parts and parts[-1] == "test":
                parts.pop()
            limits: List[str] = []
            if parts and parts[-1] in _GOARCH:
                limits.append(parts.pop())
            if parts and parts[-1] in _GOOS:
                limits.append(parts[-1])
            try:
                for child in _root(self._syntax_tree_of(comp)).children:
                    if child.type == "package_clause":
                        break  # constraint comments come before it
                    if child.type == "comment" and _CONSTRAINT_RE.match(_text(child)):
                        limits.append(" ".join(_text(child).split()))
            except Exception:
                limits.append("unreadable")
            if any(import_path == "C" for _, import_path in self._imports_of(comp)):
                limits.append("cgo")
            self._constraints[path] = tuple(limits)
        return self._constraints[path]

    def _imports_of(self, caller: Component) -> List[Tuple[Optional[str], str]]:
        """(alias, import path) for each import of the caller's file; alias None if not given."""
        caller_file = Path(caller.file_path)
        if caller_file not in self._imports:
            imports: List[Tuple[Optional[str], str]] = []
            try:
                root = _root(self._syntax_tree_of(caller))
                declarations = [c for c in root.children if c.type == "import_declaration"]
            except Exception:
                declarations = []
            for declaration in declarations:
                for spec in _import_specs(declaration):
                    path_node = spec.child_by_field_name("path")
                    alias_node = spec.child_by_field_name("name")
                    if path_node is None:
                        continue
                    if alias_node is not None and alias_node.type != "package_identifier":
                        continue  # `_` and `.` imports add no qualifier
                    alias = _text(alias_node) if alias_node is not None else None
                    imports.append((alias, _text(path_node).strip('"`')))
            self._imports[caller_file] = imports
        return self._imports[caller_file]

    def _directory_of(self, import_path: str, module_dir: Path, module_path: str) -> Optional[Path]:
        """Directory of an import path of this module, if it holds indexed functions."""
        if import_path == module_path:
            directory = module_dir
        elif import_path.startswith(module_path + "/"):
            directory = module_dir.joinpath(*import_path[len(module_path) + 1 :].split("/"))
        else:
            return None
        if directory not in self._files_in_dir:
            return None
        # A directory with its own go.mod below this one belongs to that module.
        return directory if self._module_of(directory) == (module_dir, module_path) else None

    def _module_of(self, directory: Path) -> Optional[Tuple[Path, str]]:
        """(directory of the nearest go.mod, its module path), or None without one."""
        if directory not in self._modules:
            module = None
            go_mod = directory / "go.mod"
            if go_mod.is_file():
                try:
                    match = _MODULE_RE.search(go_mod.read_text(errors="replace"))
                except OSError:
                    match = None
                if match:
                    module = (directory, match.group(1))
            elif directory.parent != directory:
                module = self._module_of(directory.parent)
            self._modules[directory] = module
        return self._modules[directory]

    def _package_name(self, directory: Path) -> Optional[str]:
        """Name in the ``package`` clause of the directory's Go files."""
        if directory not in self._package_names:
            self._package_names[directory] = None
            for comp in self._files_in_dir[directory].values():
                name = self._clause_of(comp)
                # A main file beside a package is a generator, not the package.
                if name and name != "main":
                    self._package_names[directory] = name
                    break
        return self._package_names[directory]

    def _clause_of(self, comp: Component) -> Optional[str]:
        try:
            for child in _root(self._syntax_tree_of(comp)).children:
                if child.type == "package_clause":
                    for sub in child.children:
                        if sub.type == "package_identifier":
                            return _text(sub)
        except Exception:
            return None
        return None


def _default_package_name(import_path: str) -> str:
    """The name a package without a known clause is usually imported under."""
    parts = import_path.split("/")
    if len(parts) > 1 and _MAJOR_VERSION_RE.fullmatch(parts[-1]):
        parts.pop()  # example.com/lib/v2 is package lib
    return re.sub(r"\.v\d+$", "", parts[-1])  # gopkg.in/yaml.v3 is package yaml


def _guessed_package_names(import_path: str) -> Set[str]:
    """Names an import whose package clause cannot be read may be used under.

    The usual conventions are tried; a match only ever drops an edge.
    """
    name = _default_package_name(import_path)
    return {name, name.removeprefix("go-"), name.removesuffix("-go")}


def _declarations_in(scope: Any) -> Dict[str, int]:
    """Names the direct children of ``scope`` declare, with where each declaration ends."""
    declared: Dict[str, int] = {}
    receiver = (
        scope.child_by_field_name("receiver") if scope.type == "method_declaration" else None
    )
    for child in scope.named_children:
        names = _declared_names(child)
        if receiver is not None and child == receiver:
            names += _receiver_type_parameters(child)
        for name in names:
            declared.setdefault(_text(name), child.end_byte)
    return declared


def _declared_names(node: Any) -> List[Any]:
    """Identifier nodes that one statement, clause or parameter list declares."""
    kind = node.type
    if kind == "labeled_statement":
        return [name for child in node.named_children for name in _declared_names(child)]
    if kind == "short_var_declaration":
        return _identifiers(node.child_by_field_name("left"))
    if kind in ("range_clause", "receive_statement"):
        if not any(child.type == ":=" for child in node.children):
            return []  # `=` assigns to names declared elsewhere
        return _identifiers(node.child_by_field_name("left"))
    if kind == "for_clause":
        initializer = node.child_by_field_name("initializer")
        return _declared_names(initializer) if initializer is not None else []
    if kind in ("var_spec", "const_spec", "type_spec", "type_alias"):
        return list(node.children_by_field_name("name"))
    if kind in ("var_declaration", "var_spec_list", "const_declaration", "type_declaration"):
        return [name for child in node.named_children for name in _declared_names(child)]
    if kind in ("parameter_list", "type_parameter_list"):
        return [
            name
            for child in node.named_children
            for name in child.children_by_field_name("name")
        ]
    return []


def _identifiers(expressions: Any) -> List[Any]:
    if expressions is None:
        return []
    return [node for node in expressions.named_children if node.type == "identifier"]


def _receiver_type_parameters(receiver: Any) -> List[Any]:
    """The ``K`` of a receiver such as ``(b *Box[K])``."""
    found: List[Any] = []
    stack = [(receiver, False)]
    while stack:
        node, in_arguments = stack.pop()
        if in_arguments and node.type == "type_identifier":
            found.append(node)
        in_arguments = in_arguments or node.type == "type_arguments"
        stack.extend((child, in_arguments) for child in node.named_children)
    return found


def _root(tree: Any) -> Any:
    return getattr(tree, "root_node", tree)


def _import_specs(declaration: Any) -> List[Any]:
    specs = []
    for child in declaration.children:
        if child.type == "import_spec":
            specs.append(child)
        elif child.type == "import_spec_list":
            specs.extend(c for c in child.children if c.type == "import_spec")
    return specs


def _text(node: Any) -> str:
    return node.text.decode("utf-8", "replace")
