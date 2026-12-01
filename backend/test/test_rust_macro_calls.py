"""A Rust method call inside a macro invocation is part of the call graph.

tree-sitter-rust parses a macro's arguments as one uninterpreted token_tree, so
`tri!(self.validate())` contains no call_expression. Both a user-defined macro
and a standard one must still contribute their calls, and text that only looks
like a call (a format string, a comment) must not.
"""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.file_utils import FileScanner
from src.flow.flow_analyzer import FlowAnalyzer

FILES = {
    "orders.rs": """\
macro_rules! tri {
    ($e:expr) => {
        match $e {
            Ok(v) => v,
            Err(e) => return Err(e),
        }
    };
}

pub struct OrderService;

impl OrderService {
    pub fn place(&self) -> Result<&str, String> {
        let checked = tri!(self.validate());
        debug_assert!(self.ready());
        println!("self.phantom()");
        // self.phantom();
        Ok(checked)
    }

    pub fn validate(&self) -> Result<&str, String> {
        Ok("order ok")
    }

    pub fn ready(&self) -> bool {
        true
    }

    pub fn phantom(&self) {}
}
"""
}


def _call_graph(root: Path, *, reverse: bool) -> dict[str, list[str]]:
    for rel, body in FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body)
    files = sorted(FileScanner().scan_directory(root), reverse=reverse)
    catalog = ComponentCatalog(None)
    kb = CodeAnalyzer(catalog).analyze_directory(root, "space", files=files)
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(kb.components)
    by_id = {c.id: c for c in kb.components}

    def where(cid: str) -> str:
        comp = by_id[cid]
        return f"{comp.file_path.relative_to(root)}:{cid.split('.', 1)[1]}"

    return {
        where(caller): [where(callee) for callee, _ in calls]
        for caller, calls in analyzer._call_graph.items()
        if calls
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_calls_inside_macro_arguments_reach_the_call_graph(tmp_path, reverse):
    graph = _call_graph(tmp_path, reverse=reverse)

    assert sorted(graph["orders.rs:OrderService.place"]) == [
        "orders.rs:OrderService.ready",
        "orders.rs:OrderService.validate",
    ]
    # A string literal and a comment are not calls.
    assert "orders.rs:OrderService.phantom" not in graph["orders.rs:OrderService.place"]
