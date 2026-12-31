"""Go calls into another package of the module (``store.Open()``) get an edge.

The call names the package, so it matched no component key and the edge was
dropped: ``show_dependencies`` and ``trace_flow`` stopped at the package
boundary. The import path, read against ``go.mod``, picks the directory.
"""

from pathlib import Path
from typing import Dict, Set, Tuple

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.tree_sitter_wrapper import GO_AVAILABLE
from src.flow.flow_analyzer import FlowAnalyzer

pytestmark = pytest.mark.skipif(not GO_AVAILABLE, reason="tree_sitter_go not installed")

_GO_MOD = "module example.com/app\n\ngo 1.21\n"


def _edges(tmp_path: Path, files: Dict[str, str]) -> Set[Tuple[str, str]]:
    """(caller, callee) as `<dir>/<file>:<function>` after a real analysis."""
    root = tmp_path / "repo"
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    catalog = ComponentCatalog()
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(root, "go-test")
    graph = FlowAnalyzer(catalog).build_call_graph(
        kb.components, tree_cache=analyzer.take_parsed_trees()
    )

    def label(component_id: str) -> str:
        component = next(c for c in kb.components if c.id == component_id)
        relative = Path(component.file_path).resolve().relative_to(root.resolve())
        return f"{relative.as_posix()}:{component.get_simple_name()}"

    return {
        (label(caller), label(callee)) for caller, callees in graph.items() for callee in callees
    }


def test_a_call_to_a_function_of_an_imported_package_gets_an_edge(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": 'package main\n\nimport "example.com/app/store"\n\n'
            "func setup() {}\n\nfunc main() {\n\tsetup()\n\tstore.Open()\n}\n",
            "store/store.go": "package store\n\nfunc Open() {}\n",
        },
    )
    assert ("main.go:main", "store/store.go:Open") in edges
    assert ("main.go:main", "main.go:setup") in edges


def test_an_aliased_import_and_a_grouped_import_resolve(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": 'package main\n\nimport (\n\t"fmt"\n\ts "example.com/app/store"\n)\n\n'
            'func main() {\n\tfmt.Println("x")\n\ts.Open()\n}\n',
            "store/store.go": "package store\n\nfunc Open() {}\n",
        },
    )
    assert edges == {("main.go:main", "store/store.go:Open")}


def test_the_package_clause_names_the_package_not_the_directory(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": 'package main\n\nimport "example.com/app/go-store"\n\n'
            "func main() {\n\tstore.Open()\n}\n",
            "go-store/store.go": "package store\n\nfunc Open() {}\n",
        },
    )
    assert edges == {("main.go:main", "go-store/store.go:Open")}


@pytest.mark.parametrize("imported", ["internal/a/store", "internal/b/store"])
def test_same_named_packages_resolve_to_the_imported_one(tmp_path, imported):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": f'package main\n\nimport "example.com/app/{imported}"\n\n'
            "func main() {\n\tstore.Open()\n}\n",
            "internal/a/store/store.go": "package store\n\nfunc Open() {}\n",
            "internal/b/store/store.go": "package store\n\nfunc Open() {}\n",
        },
    )
    assert edges == {("main.go:main", f"{imported}/store.go:Open")}


def test_a_standard_library_import_does_not_reach_a_local_package_of_that_name(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": 'package main\n\nimport "errors"\n\n'
            'func main() {\n\t_ = errors.New("x")\n}\n',
            "errors/errors.go": "package errors\n\nfunc New(s string) error { return nil }\n",
        },
    )
    assert edges == set()


def test_no_edge_without_a_go_mod_or_into_a_test_file(tmp_path):
    files = {
        "main.go": 'package main\n\nimport "example.com/app/store"\n\n'
        "func main() {\n\tstore.Open()\n\tstore.Helper()\n}\n",
        "store/store.go": "package store\n\nfunc Open() {}\n",
        "store/store_test.go": "package store\n\nfunc Helper() {}\n",
    }
    assert _edges(tmp_path / "no-mod", files) == set()
    assert _edges(tmp_path / "mod", {"go.mod": _GO_MOD, **files}) == {
        ("main.go:main", "store/store.go:Open")
    }


_STORE = "package store\n\nfunc Open() {}\n"


@pytest.mark.parametrize(
    "body",
    [
        "func run(store Opener) {\n\tstore.Open()\n}\n",
        "func run() {\n\tstore := dial()\n\tstore.Open()\n}\n",
        "func run() {\n\tvar store Opener\n\tstore.Open()\n}\n",
        "func (store *Server) run() {\n\tstore.Open()\n}\n",
        "func run(all []Opener) {\n\tfor _, store := range all {\n\t\tstore.Open()\n\t}\n}\n",
        "func run() {\n\teach(func(store Opener) {\n\t\tstore.Open()\n\t})\n}\n",
    ],
    ids=["parameter", "short-var", "var", "receiver", "range", "closure-parameter"],
)
def test_a_local_that_shadows_the_package_is_not_the_package(tmp_path, body):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": 'package main\n\nimport "example.com/app/store"\n\n'
            "type Opener interface{ Open() }\ntype Server struct{}\n\n" + body,
            "store/store.go": _STORE,
        },
    )
    assert not [callee for _, callee in edges if callee == "store/store.go:Open"]


def test_the_import_wins_over_a_same_named_method_elsewhere(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": 'package main\n\nimport (\n\t"errors"\n\t"example.com/app/store"\n)\n\n'
            'func main() {\n\tstore.Open()\n\terrors.New("x")\n}\n',
            "store/store.go": _STORE,
            "tool.py": "class store:\n    def Open(self):\n        pass\n\n\n"
            "class errors:\n    def New(self):\n        pass\n",
        },
    )
    assert {callee for caller, callee in edges if caller == "main.go:main"} == {
        "store/store.go:Open"
    }


def test_no_edge_into_a_nested_module_that_shares_the_import_path(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD + "\nreplace example.com/app/sub => ./dep\n",
            "main.go": 'package main\n\nimport "example.com/app/sub"\n\n'
            "func main() {\n\tsub.Open()\n}\n",
            "sub/go.mod": "module example.com/unrelated\n",
            "sub/pkg.go": "package sub\n\nfunc Open() {}\n",
        },
    )
    assert edges == set()


def test_no_edge_when_build_variants_leave_two_candidates(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": 'package main\n\nimport "example.com/app/store"\n\n'
            "func main() {\n\tstore.Open()\n}\n",
            "store/open_linux.go": _STORE,
            "store/open_windows.go": _STORE,
        },
    )
    assert edges == set()


_SHADOWING_MAIN = 'package main\n\nimport "example.com/app/store"\n\ntype Opener interface{ Open() }\n\n'


def test_a_type_parameter_that_shadows_the_package_is_not_the_package(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": _SHADOWING_MAIN + "func run[store Opener](v store) {\n\tstore.Open(v)\n}\n",
            "store/store.go": _STORE,
        },
    )
    assert not [callee for _, callee in edges if callee == "store/store.go:Open"]


@pytest.mark.parametrize(
    "body",
    [
        "func run() {\n\tstore.Open()\n\tif ready() {\n\t\tstore := dial()\n\t\tstore.Close()\n\t}\n}\n",
        "func run() {\n\tstore := dial(store.Open())\n\t_ = store\n}\n",
        "func run() {\n\tfor _, store := range store.Open() {\n\t\t_ = store\n\t}\n}\n",
        "func run() {\n\t{\n\t\tstore := dial()\n\t\t_ = store\n\t}\n\tstore.Open()\n}\n",
    ],
    ids=["later-inner-block", "own-right-hand-side", "range-source", "after-the-block"],
)
def test_a_call_outside_the_shadowing_scope_still_reaches_the_package(tmp_path, body):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": _SHADOWING_MAIN + body,
            "store/store.go": _STORE,
            "tool.py": "class store:\n    def Open(self):\n        pass\n",
        },
    )
    assert ("main.go:run", "store/store.go:Open") in edges
    assert not [callee for _, callee in edges if callee.startswith("tool.py")]


@pytest.mark.parametrize(
    "main",
    [
        # The clause of an import from outside the module cannot be read.
        'package main\n\nimport "example.com/lib/go-store"\n\nfunc run() {\n\tstore.Open()\n}\n',
        _SHADOWING_MAIN + "func run(store Opener) {\n\tstore.Open()\n}\n",
    ],
    ids=["unguessable-external-name", "shadowed"],
)
def test_a_go_call_never_links_to_another_language(tmp_path, main):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": main,
            "store/store.go": _STORE,
            "tool.py": "class store:\n    def Open(self):\n        pass\n",
        },
    )
    assert not [callee for _, callee in edges if callee.startswith("tool.py")]


@pytest.mark.parametrize(
    "store_files",
    [
        {
            "store/open_linux.go": "package store\n\nfunc Open() {}\n",
            "store/open_windows.go": "package store\n\nvar Open = func() {}\n",
        },
        {
            "store/open.go": "//go:build linux\n\npackage store\n\nfunc Open() {}\n",
            "store/other.go": "//go:build !linux\n\npackage store\n\nvar Open = func() {}\n",
        },
    ],
    ids=["name-suffix", "go-build-line"],
)
def test_no_edge_to_a_platform_function_from_a_file_built_elsewhere(tmp_path, store_files):
    main = _SHADOWING_MAIN + "func run() {\n\tstore.Open()\n}\n"
    edges = _edges(tmp_path, {"go.mod": _GO_MOD, "main.go": main, **store_files})
    assert not [callee for _, callee in edges if callee.endswith(":Open")]


@pytest.mark.parametrize(
    "header",
    [
        "// Copyright.\n/*\n * License.\n */\n\n//go:build linux\n\npackage store\n",
        "//go:build\tlinux\n\npackage store\n",
        'package store\n\nimport "C"\n',
    ],
    ids=["after-a-license-comment", "tab-separated", "cgo"],
)
def test_no_edge_to_a_constrained_file_whatever_marks_it(tmp_path, header):
    main = _SHADOWING_MAIN + "func run() {\n\tstore.Open()\n}\n"
    edges = _edges(
        tmp_path,
        {"go.mod": _GO_MOD, "main.go": main, "store/open.go": header + "\nfunc Open() {}\n"},
    )
    assert not [callee for _, callee in edges if callee.endswith(":Open")]


def test_an_alias_wins_over_a_name_guessed_for_an_earlier_import(tmp_path):
    main = (
        "package main\n\n"
        'import (\n\t"example.com/lib/go-store"\n\tstore "example.com/app/kv"\n)\n\n'
        "func run() {\n\tstore.Open()\n}\n"
    )
    edges = _edges(
        tmp_path,
        {"go.mod": _GO_MOD, "main.go": main, "kv/kv.go": "package kv\n\nfunc Open() {}\n"},
    )
    assert ("main.go:run", "kv/kv.go:Open") in edges


@pytest.mark.parametrize("name", ["_backup.go", ".backup.go"])
def test_a_file_the_go_tool_ignores_is_not_a_target(tmp_path, name):
    main = _SHADOWING_MAIN + "func run() {\n\tstore.Open()\n}\n"
    edges = _edges(
        tmp_path,
        {"go.mod": _GO_MOD, "main.go": main, f"store/{name}": "package store\n\nfunc Open() {}\n"},
    )
    assert not [callee for _, callee in edges if callee.endswith(":Open")]


def test_a_labeled_declaration_shadows_the_package(tmp_path):
    main = _SHADOWING_MAIN + "func run() {\nready:\n\tstore := dial()\n\tstore.Open()\n\tgoto ready\n}\n"
    edges = _edges(tmp_path, {"go.mod": _GO_MOD, "main.go": main, "store/store.go": _STORE})
    assert ("main.go:run", "store/store.go:Open") not in edges


def test_the_platform_suffix_is_read_before_the_first_dot(tmp_path):
    main = _SHADOWING_MAIN + "func run() {\n\tstore.Open()\n}\n"
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": main,
            "store/open_linux.gen.go": "package store\n\nfunc Open() {}\n",
        },
    )
    assert not [callee for _, callee in edges if callee.endswith(":Open")]


def test_a_generator_in_the_directory_does_not_name_the_package(tmp_path):
    main = _SHADOWING_MAIN + "func run() {\n\tstore.Open()\n}\n"
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main.go": main,
            "store/a_gen.go": "//go:build ignore\n\npackage main\n\nfunc main() {}\n",
            "store/store.go": _STORE,
        },
    )
    assert ("main.go:run", "store/store.go:Open") in edges


def test_a_function_of_a_main_file_beside_the_package_is_not_a_target(tmp_path):
    generator = (
        '//go:build ignore\n\npackage main\n\nimport "example.com/app/store"\n\n'
        "func Open() {}\n\nfunc main() {\n\tstore.Open()\n}\n"
    )
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "store/gen.go": generator,
            "store/store.go": "package store\n\nvar Open = openStore\n\nfunc openStore() {}\n",
        },
    )
    assert ("store/gen.go:main", "store/gen.go:Open") not in edges


def test_a_platform_file_reaches_a_function_built_with_it(tmp_path):
    edges = _edges(
        tmp_path,
        {
            "go.mod": _GO_MOD,
            "main_linux.go": _SHADOWING_MAIN + "func run() {\n\tstore.Open()\n}\n",
            "store/open_linux.go": "package store\n\nfunc Open() {}\n",
        },
    )
    assert ("main_linux.go:run", "store/open_linux.go:Open") in edges
