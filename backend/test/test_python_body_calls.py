"""Python calls evaluated outside a function belong to the binding they initialize.

A module variable (`SETTINGS = load_settings()`) and a class attribute
(`queryset = visible_orders()`) run at import time and class-body time, so no
callable component owns their calls. The binding the parser already indexes for
the assignment becomes the caller, which is what makes `show_dependencies`
report a dependent for functions only used that way.
"""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.flow.flow_analyzer import FlowAnalyzer

QUERIES = (
    "def visible_orders() -> list:\n"
    '    return ["order 1"]\n\n\n'
    "def load_settings() -> dict:\n"
    '    return {"currency": "EUR"}\n'
)

VIEWS = (
    "from shop.queries import load_settings, visible_orders\n\n"
    "SETTINGS = load_settings()\n\n\n"
    "class OrderView:\n"
    "    queryset = visible_orders()\n\n"
    "    def get(self) -> list:\n"
    "        return self.queryset\n"
)

FILES = {"shop/queries.py": QUERIES, "shop/views.py": VIEWS}


def _analyze(root: Path, files: dict[str, str], *, reverse: bool):
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body)
    catalog = ComponentCatalog(None)
    kb = CodeAnalyzer(catalog).analyze_directory(root, "space")
    components = sorted(kb.components, key=lambda c: str(c.file_path), reverse=reverse)
    flow = FlowAnalyzer(catalog)
    flow.build_call_graph(components)
    return flow, {component.id: component for component in components}


def _component_id(components_by_id: dict, suffix: str) -> str:
    matches = [component_id for component_id in components_by_id if component_id.endswith(suffix)]
    assert len(matches) == 1, f"expected exactly one component ending in {suffix!r}: {matches}"
    return matches[0]


def _dependents(flow: FlowAnalyzer, component_id: str) -> list[str]:
    return flow.analyze_dependencies(component_id).dependents


@pytest.mark.parametrize("reverse", [False, True])
def test_module_and_class_body_calls_are_attributed_to_the_binding(tmp_path, reverse):
    flow, components_by_id = _analyze(tmp_path, FILES, reverse=reverse)

    settings = _component_id(components_by_id, ".SETTINGS")
    queryset = _component_id(components_by_id, ".OrderView.queryset")
    load_settings = _component_id(components_by_id, ".load_settings")
    visible_orders = _component_id(components_by_id, ".visible_orders")

    # The components the issue names as the owners, in either file order.
    assert _dependents(flow, load_settings) == [settings]
    assert _dependents(flow, visible_orders) == [queryset]


@pytest.mark.parametrize("reverse", [False, True])
def test_module_level_binding_in_a_file_without_functions_gets_an_edge(tmp_path, reverse):
    files = {
        "shop/queries.py": QUERIES,
        "shop/registry.py": "from shop.queries import load_settings\n\nCONFIG = load_settings()\n",
    }

    flow, components_by_id = _analyze(tmp_path, files, reverse=reverse)

    config = _component_id(components_by_id, ".CONFIG")
    load_settings = _component_id(components_by_id, ".load_settings")
    assert _dependents(flow, load_settings) == [config]


@pytest.mark.parametrize("reverse", [False, True])
def test_unassigned_module_level_call_has_no_owner_and_does_not_crash(tmp_path, reverse):
    files = {
        "shop/queries.py": QUERIES,
        "shop/bootstrap.py": "from shop.queries import visible_orders\n\nvisible_orders()\n",
    }

    flow, components_by_id = _analyze(tmp_path, files, reverse=reverse)

    visible_orders = _component_id(components_by_id, ".visible_orders")
    # No binding receives the call, so no owner is invented for it.
    assert _dependents(flow, visible_orders) == []


@pytest.mark.parametrize("reverse", [False, True])
def test_assignment_inside_a_function_is_not_a_new_caller(tmp_path, reverse):
    files = {
        "shop/queries.py": QUERIES,
        "shop/service.py": (
            "from shop.queries import visible_orders\n\n\n"
            "def orders() -> list:\n"
            "    cached = visible_orders()\n"
            "    return cached\n"
        ),
    }

    flow, components_by_id = _analyze(tmp_path, files, reverse=reverse)

    orders = _component_id(components_by_id, ".orders")
    visible_orders = _component_id(components_by_id, ".visible_orders")
    # The enclosing function stays the only caller; the local variable is not a
    # second caller of the function the initializer happens to call.
    assert _dependents(flow, visible_orders) == [orders]


@pytest.mark.parametrize("reverse", [False, True])
def test_dependents_of_a_called_class_are_reported(tmp_path, reverse):
    files = {
        "shop/serializer.py": "class TaggedSerializer:\n    pass\n",
        "shop/sessions.py": (
            "from shop.serializer import TaggedSerializer\n\n"
            "session_serializer = TaggedSerializer()\n"
        ),
    }

    flow, components_by_id = _analyze(tmp_path, files, reverse=reverse)

    serializer = _component_id(components_by_id, ".TaggedSerializer")
    session_serializer = _component_id(components_by_id, ".session_serializer")
    # A class has no calls of its own, but being called is a real relationship:
    # the module-level binding that builds it is its dependent.
    assert _dependents(flow, serializer) == [session_serializer]
