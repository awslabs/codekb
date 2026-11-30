"""A bare TypeScript/JavaScript call resolves only to a TS/JS declaration.

A TS/JS bare call names a module-scope binding or an imported binding. It cannot
name a function in another language, so the repository-wide simple-name lookup
must not bind e.g. an imported ``round`` to a Python ``round`` (#76). Genuine
same-file and same-module declarations must still resolve.
"""

from pathlib import Path
from typing import Dict, List, Tuple

import pytest

try:  # pragma: no cover - import guards, mirroring the other TS/JS modules
    import tree_sitter_javascript  # noqa: F401

    JS_AVAILABLE = True
except ImportError:  # pragma: no cover
    JS_AVAILABLE = False

try:  # pragma: no cover
    import tree_sitter_typescript  # noqa: F401

    TS_AVAILABLE = True
except ImportError:  # pragma: no cover
    TS_AVAILABLE = False

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import Component
from src.flow.flow_analyzer import FlowAnalyzer

requires_ts = pytest.mark.skipif(not TS_AVAILABLE, reason="tree_sitter_typescript not installed")
requires_js = pytest.mark.skipif(not JS_AVAILABLE, reason="tree_sitter_javascript not installed")


def _analyze(
    root: Path, files: Dict[str, str], *, reverse: bool
) -> Tuple[FlowAnalyzer, List[Component]]:
    """Write a mixed-language tree and build one real call graph over it.

    Components are ordered by file path (optionally reversed), which is the
    order the analyzer indexes names in, so each case covers both file orders.
    """
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    catalog = ComponentCatalog(None)
    knowledge_base = CodeAnalyzer(catalog).analyze_directory(root, "space")
    components = sorted(knowledge_base.components, key=lambda c: str(c.file_path), reverse=reverse)

    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(components)
    return analyzer, components


def _component(components: List[Component], relative_path: str, simple_name: str) -> Component:
    for component in components:
        if str(component.file_path).endswith(relative_path) and (
            component.get_simple_name() == simple_name
        ):
            return component
    raise AssertionError(f"no {simple_name} in {relative_path}")


_PYTHON_ROUND = "def round(amount, digits):\n    return int(amount * 10**digits) / 10**digits\n"


@requires_ts
@pytest.mark.parametrize("reverse", [False, True])
def test_imported_bare_call_does_not_reach_a_python_function(tmp_path, reverse):
    files = {
        "shop/billing.py": _PYTHON_ROUND,
        "shop/web/cart.ts": (
            'import { round } from "lodash";\n'
            "\n"
            "export function total(prices: number[]): number {\n"
            "  return round(prices[0] + prices[1], 2);\n"
            "}\n"
        ),
    }
    analyzer, components = _analyze(tmp_path, files, reverse=reverse)
    total = _component(components, "shop/web/cart.ts", "total")
    billing_round = _component(components, "shop/billing.py", "round")

    assert analyzer._call_graph[total.id] == []
    assert analyzer.analyze_dependencies(billing_round.id).dependents == []


@requires_js
@pytest.mark.parametrize("reverse", [False, True])
def test_imported_javascript_bare_call_does_not_reach_a_python_function(tmp_path, reverse):
    files = {
        "shop/billing.py": _PYTHON_ROUND,
        "shop/web/cart.js": (
            'import { round } from "lodash";\n'
            "\n"
            "export function total(prices) {\n"
            "  return round(prices[0] + prices[1], 2);\n"
            "}\n"
        ),
    }
    analyzer, components = _analyze(tmp_path, files, reverse=reverse)
    total = _component(components, "shop/web/cart.js", "total")
    billing_round = _component(components, "shop/billing.py", "round")

    assert analyzer._call_graph[total.id] == []
    assert analyzer.analyze_dependencies(billing_round.id).dependents == []


@requires_ts
@pytest.mark.parametrize("reverse", [False, True])
def test_bare_call_still_reaches_a_typescript_declaration_of_the_name(tmp_path, reverse):
    files = {
        "shop/billing.py": _PYTHON_ROUND,
        "shop/web/money.ts": (
            "export function round(value: number, digits: number): number {\n  return value;\n}\n"
        ),
        "shop/web/cart.ts": (
            'import { round } from "./money";\n'
            "\n"
            "export function total(prices: number[]): number {\n"
            "  return round(prices[0] + prices[1], 2);\n"
            "}\n"
        ),
    }
    analyzer, components = _analyze(tmp_path, files, reverse=reverse)
    total = _component(components, "shop/web/cart.ts", "total")
    money_round = _component(components, "shop/web/money.ts", "round")
    billing_round = _component(components, "shop/billing.py", "round")

    assert [callee for callee, _ in analyzer._call_graph[total.id]] == [money_round.id]
    assert analyzer.analyze_dependencies(billing_round.id).dependents == []


@requires_ts
@pytest.mark.parametrize("reverse", [False, True])
def test_bare_call_still_reaches_a_function_in_the_same_file(tmp_path, reverse):
    files = {
        "shop/billing.py": _PYTHON_ROUND,
        "shop/web/cart.ts": (
            "function round(value: number, digits: number): number {\n"
            "  return value;\n"
            "}\n"
            "\n"
            "export function total(prices: number[]): number {\n"
            "  return round(prices[0] + prices[1], 2);\n"
            "}\n"
        ),
    }
    analyzer, components = _analyze(tmp_path, files, reverse=reverse)
    total = _component(components, "shop/web/cart.ts", "total")
    local_round = _component(components, "shop/web/cart.ts", "round")
    billing_round = _component(components, "shop/billing.py", "round")

    assert [callee for callee, _ in analyzer._call_graph[total.id]] == [local_round.id]
    assert analyzer.analyze_dependencies(billing_round.id).dependents == []
