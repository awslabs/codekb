"""A Python function used as a value is a dependent of the component that holds it.

A hook in a list or dict, a default argument, and a callback passed by keyword
are references to the function, not calls to it. They must still give the
function an incoming edge, or `show_dependencies` reports no users at all.
"""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.flow.flow_analyzer import FlowAnalyzer

HOOKS = (
    "def send_receipt(order: str) -> str:\n"
    '    return f"receipt for {order}"\n\n\n'
    "def update_stock(order: str) -> str:\n"
    '    return f"stock updated for {order}"\n'
)


def _build(root: Path, files: dict[str, str], *, reverse: bool):
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    catalog = ComponentCatalog(None)
    knowledge_base = CodeAnalyzer(catalog).analyze_directory(root, "space")
    components = sorted(knowledge_base.components, key=lambda c: str(c.file_path), reverse=reverse)
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(components)
    return analyzer, components


def _id(components, suffix: str) -> str:
    return next(c.id for c in components if c.id.endswith(f".{suffix}"))


def _label(components, component_id: str) -> str:
    """`space::events<hash>.notify` -> `events:notify`, using the local id parts."""
    comp = next(c for c in components if c.id == component_id)
    return f"{comp.file_path.stem}:{component_id.split('.', 1)[1]}"


def _dependents(components, analyzer, suffix: str) -> list[str]:
    analysis = analyzer.analyze_dependencies(_id(components, suffix))
    return sorted(_label(components, d) for d in analysis.dependents)


# The issue's reproduction: `send_receipt` is used by the module-level hook list
# and by a default argument; `update_stock` by the same list and by `key=`.
ISSUE_FILES = {
    "shop/events.py": (
        "from shop.hooks import send_receipt, update_stock\n"
        "\n"
        "ON_PAID = [send_receipt, update_stock]\n"
        "\n"
        "\n"
        "def run_paid(order: str) -> list:\n"
        "    return [hook(order) for hook in ON_PAID]\n"
        "\n"
        "\n"
        "def notify(order: str, callback=send_receipt) -> str:\n"
        "    return callback(order)\n"
        "\n"
        "\n"
        "def sorted_orders(orders: list) -> list:\n"
        "    return sorted(orders, key=update_stock)\n"
    ),
    "shop/hooks.py": HOOKS,
}


@pytest.mark.parametrize("reverse", [False, True])
def test_value_references_give_the_function_dependents(tmp_path, reverse):
    analyzer, components = _build(tmp_path, ISSUE_FILES, reverse=reverse)

    assert _dependents(components, analyzer, "send_receipt") == ["events:ON_PAID", "events:notify"]
    assert _dependents(components, analyzer, "update_stock") == [
        "events:ON_PAID",
        "events:sorted_orders",
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_reference_edges_do_not_invent_calls(tmp_path, reverse):
    analyzer, components = _build(tmp_path, ISSUE_FILES, reverse=reverse)

    # `hook(order)` in the comprehension calls a local loop variable, not a
    # component, and no other call in the fixture resolves. Every edge is the
    # value reference recorded at the line where the name is read.
    run_paid = _id(components, "run_paid")
    assert analyzer._call_graph[run_paid] == []

    notify = _id(components, "notify")
    assert sorted(target for target, _ in analyzer._call_graph[notify]) == [
        _id(components, "send_receipt")
    ]
    assert [line for _, line in analyzer._call_graph[notify]] == [10]


@pytest.mark.parametrize("reverse", [False, True])
def test_three_value_forms_and_a_nested_function(tmp_path, reverse):
    files = {
        "shop/hooks.py": HOOKS,
        "shop/forms.py": (
            "from shop.hooks import send_receipt, update_stock\n"
            "\n"
            'CALLBACKS = {"paid": send_receipt}\n'
            "POOL = [update_stock]\n"
            "\n"
            "\n"
            "def register(callback=send_receipt):\n"
            "    return [send_receipt, update_stock]\n"
            "\n"
            "\n"
            "def sort_by_stock(orders):\n"
            "    return sorted(orders, key=update_stock)\n"
            "\n"
            "\n"
            "def wire():\n"
            "    return register(callback=send_receipt)\n"
            "\n"
            "\n"
            "def outer():\n"
            "    def inner(value):\n"
            "        return value\n"
            "\n"
            "    return inner\n"
        ),
    }
    analyzer, components = _build(tmp_path, files, reverse=reverse)

    def edges_of(suffix: str) -> list[str]:
        edges = analyzer._call_graph[_id(components, suffix)]
        return sorted({_label(components, target) for target, _ in edges})

    # dict value and list element, held by module-level variables
    assert edges_of("CALLBACKS") == ["hooks:send_receipt"]
    assert edges_of("POOL") == ["hooks:update_stock"]
    # default argument, list inside a function, and `key=` callback
    assert edges_of("register") == ["hooks:send_receipt", "hooks:update_stock"]
    assert edges_of("sort_by_stock") == ["hooks:update_stock"]
    # callback passed by keyword, alongside the call to `register` itself
    assert edges_of("wire") == ["forms:register", "hooks:send_receipt"]
    # a nested function name is a reference to that component
    assert edges_of("outer") == ["forms:outer.inner"]


NEGATIVE_FILES = {
    "shop/hooks.py": HOOKS,
    # The import alone only makes the names available.
    "shop/import_only.py": (
        "from shop.hooks import send_receipt, update_stock  # send_receipt is imported\n"
    ),
    # String literals and comments are not references.
    "shop/literals.py": (
        "from shop.hooks import send_receipt\n"
        "\n"
        'MESSAGE = "send_receipt"\n'
        "# send_receipt in a comment\n"
        'NOTES = {"hook": "update_stock"}\n'
    ),
    # An attribute named like the function is a different value.
    "shop/attributes.py": (
        "from shop.hooks import update_stock\n"
        "\n"
        "\n"
        "class Mailer:\n"
        "    send_receipt = None\n"
        "\n"
        "    def configure(self):\n"
        '        self.send_receipt = "update_stock"\n'
        "\n"
        "    def read(self):\n"
        "        return self.send_receipt\n"
    ),
    # Two functions share the name, so a bare use cannot pick one.
    "shop/a.py": "def shared_hook(value):\n    return value\n",
    "shop/b.py": "def shared_hook(value):\n    return value\n",
    "shop/ambiguous.py": "CALLBACKS = [shared_hook]\n",
    # A local binding shadows the module function of the same name.
    "shop/shadow.py": (
        "def hook(value):\n"
        "    return value\n"
        "\n"
        "\n"
        "def uses_parameter(hook):\n"
        "    return hook\n"
        "\n"
        "\n"
        "def loop_variable(items):\n"
        "    for hook in items:\n"
        "        pass\n"
        "    return sorted(items)\n"
        "\n"
        "\n"
        "def splat_parameters(*send_receipt, **update_stock):\n"
        "    return send_receipt, update_stock\n"
    ),
}


@pytest.mark.parametrize("reverse", [False, True])
def test_precision_cases_add_no_edge(tmp_path, reverse):
    analyzer, components = _build(tmp_path, NEGATIVE_FILES, reverse=reverse)

    assert _dependents(components, analyzer, "send_receipt") == []
    assert _dependents(components, analyzer, "update_stock") == []
    assert _dependents(components, analyzer, "shared_hook") == []
    assert _dependents(components, analyzer, "hook") == []
    # Nothing in this tree reads a function as a value.
    assert {cid: edges for cid, edges in analyzer._call_graph.items() if edges} == {}
