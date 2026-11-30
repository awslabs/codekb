"""A TypeScript/JavaScript bare call binds to the caller file's named import.

The call graph used to resolve a bare call by its simple name across the whole
repository. The target then depended on the order files were indexed in, and an
aliased import (``import { validate as validateOrder }``) produced no edge at
all. The calling file's own ``import`` names both the module and the exported
symbol, so it decides the target regardless of file order.
"""

from pathlib import Path
from typing import Dict

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.file_utils import FileScanner
from src.flow.flow_analyzer import FlowAnalyzer

FILES = {
    "checkout.ts": (
        'import { validate } from "./payments";\n'
        "\n"
        "export function pay(): string {\n"
        "  return validate();\n"
        "}\n"
    ),
    "orders.ts": 'export function validate(): string {\n  return "order ok";\n}\n',
    "payments.ts": 'export function validate(): string {\n  return "payment ok";\n}\n',
    "refund.ts": (
        'import { validate as validateOrder } from "./orders";\n'
        "\n"
        "export function refund(): string {\n"
        "  return validateOrder();\n"
        "}\n"
    ),
}


def _edges(tmp_path: Path, files: Dict[str, str], *, reverse: bool = False) -> Dict[str, list[str]]:
    """Write the tree, index it in one file order, and return the non-empty edges."""
    for relative, body in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    scanned = sorted(FileScanner().scan_directory(tmp_path), reverse=reverse)
    catalog = ComponentCatalog(None)
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(tmp_path, "space", files=scanned)
    flow = FlowAnalyzer(catalog)
    graph = flow.build_call_graph(kb.components, tree_cache=analyzer.take_parsed_trees())
    by_id = {component.id: component for component in kb.components}

    def where(component_id: str) -> str:
        component = by_id[component_id]
        return f"{component.file_path.relative_to(tmp_path)}:{component.id.split('.', 1)[1]}"

    return {
        where(caller): sorted(where(callee) for callee in callees)
        for caller, callees in graph.items()
        if callees
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_named_import_binds_to_the_imported_module_in_any_file_order(tmp_path, reverse):
    assert _edges(tmp_path, FILES, reverse=reverse) == {
        "checkout.ts:pay": ["payments.ts:validate"],
        "refund.ts:refund": ["orders.ts:validate"],
    }


def test_javascript_named_import_binds_to_the_imported_module(tmp_path):
    files = {
        "checkout.js": (
            'import { validate } from "./payments";\n'
            "\n"
            "export function pay() {\n"
            "  return validate();\n"
            "}\n"
        ),
        "orders.js": 'export function validate() {\n  return "order ok";\n}\n',
        "payments.js": 'export function validate() {\n  return "payment ok";\n}\n',
    }

    assert _edges(tmp_path, files) == {"checkout.js:pay": ["payments.js:validate"]}


def test_import_of_a_directory_binds_to_its_index_file(tmp_path):
    files = {
        "checkout.ts": (
            'import { validate } from "./payments";\n'
            "\n"
            "export function pay(): string {\n"
            "  return validate();\n"
            "}\n"
        ),
        "orders.ts": 'export function validate(): string {\n  return "order ok";\n}\n',
        "payments/index.ts": 'export function validate(): string {\n  return "payment ok";\n}\n',
    }

    assert _edges(tmp_path, files) == {"checkout.ts:pay": ["payments/index.ts:validate"]}


def test_a_bare_call_without_an_import_keeps_name_resolution(tmp_path):
    # No import declares `helper`, so the existing repository-wide name lookup
    # still supplies the target.
    files = {
        "app.ts": "export function run(): string {\n  return helper();\n}\n",
        "lib.ts": 'export function helper(): string {\n  return "lib";\n}\n',
    }

    assert _edges(tmp_path, files) == {"app.ts:run": ["lib.ts:helper"]}
