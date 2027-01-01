""".tsx files are parsed with the TSX grammar, .ts files with the TypeScript one.

The TypeScript grammar has no JSX, so a JSX element in a .tsx file is an
ERROR node and any call inside it (``<div>{formatName(n)}</div>``) never
reaches the call graph. The TSX grammar is a superset for everything else, but
it reads ``<T>value`` as JSX, so plain .ts files must keep the TypeScript one.
"""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.tree_sitter_wrapper import TYPESCRIPT_AVAILABLE, TreeSitterWrapper
from src.flow.flow_analyzer import FlowAnalyzer

pytestmark = pytest.mark.skipif(
    not TYPESCRIPT_AVAILABLE, reason="tree_sitter_typescript not installed"
)

_UTIL = "export function formatName(n: string): string {\n  return n.trim();\n}\n"

_CARD = (
    "import { formatName } from './util';\n"
    "\n"
    "export function Card(props: { name: string }) {\n"
    "  return <div>{formatName(props.name)}</div>;\n"
    "}\n"
)


def _write(root: Path, files: dict) -> None:
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)


def _short(component_id: str) -> str:
    """``space::Card<hash>.Card`` -> ``Card``: the name after the file stem."""
    return component_id.split("::", 1)[-1].rsplit(".", 1)[-1]


def test_a_call_inside_jsx_in_a_tsx_file_gets_a_call_edge(tmp_path):
    root = tmp_path / "repo"
    _write(root, {"util.ts": _UTIL, "Card.tsx": _CARD})

    catalog = ComponentCatalog()
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(root, "tsx-test")
    flow = FlowAnalyzer(catalog)
    call_graph = flow.build_call_graph(kb.components, tree_cache=analyzer.take_parsed_trees())

    edges = {
        (_short(caller), _short(callee))
        for caller, callees in call_graph.items()
        for callee in callees
    }
    assert ("Card", "formatName") in edges


@pytest.mark.parametrize("name", ["Card.tsx", "Card.TSX"])
def test_a_tsx_file_parses_without_syntax_errors(tmp_path, name):
    path = tmp_path / name
    path.write_text(_CARD)

    result = TreeSitterWrapper().parse_file(path, "typescript")

    assert not result.syntax_tree.has_error
    assert [c.name.rsplit(".", 1)[-1] for c in result.components] == ["Card"]


def test_a_ts_file_keeps_the_typescript_grammar(tmp_path):
    # An angle-bracket type assertion is valid TypeScript but not valid TSX.
    path = tmp_path / "cast.ts"
    path.write_text("export function toNumber(x: unknown): number {\n  return <number>x;\n}\n")

    result = TreeSitterWrapper().parse_file(path, "typescript")

    assert not result.syntax_tree.has_error
