"""Regression tests for Java anonymous classes and enum constant bodies.

A method declared in an anonymous class body (`new Runnable() { void run() }`)
or in an enum constant body (`OPEN { ... }`) used to be indexed as a method of
the enclosing class or enum. That gave the class methods it does not declare,
turned a same-named method (`toString`) into an overload of the class's own
method — so BOTH ids gained a hash and the class's method lost its plain id —
and let a field-receiver call bind to the anonymous class's method.

Under V2 an anonymous class is a component of its own (`Orders$1`) owning the
declarations in its body, and an enum constant with a body is a component
(`Status.OPEN`) owning its overrides. Legacy V1 spaces keep the old indexing.
"""

import tempfile
from pathlib import Path

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import IdScheme
from src.flow.flow_analyzer import FlowAnalyzer


ORDERS = """package shop;

public class Orders {
    public String toString() { return "orders"; }

    private final Runnable auditor = new Runnable() {
        @Override
        public void run() { audit("run"); }
        @Override
        public String toString() { return "auditor"; }
    };

    void audit(String what) {}

    enum Status {
        OPEN { @Override boolean terminal() { return false; } },
        CLOSED { @Override boolean terminal() { return true; } };
        abstract boolean terminal();
    }
}
"""

REPORT = """package shop;

public class Report {
    private final Orders orders = new Orders();

    public String title() { return orders.toString(); }
}
"""

FILES = {"shop/Orders.java": ORDERS, "shop/Report.java": REPORT}


def _write_fixture() -> dict[str, Path]:
    root = Path(tempfile.mkdtemp())
    paths = {}
    for rel, content in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        paths[rel] = path
    return paths


def _analyze(scheme: IdScheme = IdScheme.V2_PATH, reverse_files: bool = False):
    """Analyze the fixture, returning (catalog, analyzer, knowledge base)."""
    paths = _write_fixture()
    files = list(paths.values())
    if reverse_files:
        files = list(reversed(files))
    catalog = ComponentCatalog()
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(
        paths["shop/Orders.java"].parent.parent,
        space_id="t",
        id_scheme=scheme,
        files=files,
    )
    return catalog, analyzer, kb


def _by_name(components, name, kind=None):
    return [
        c
        for c in components
        if c.get_simple_name() == name and (kind is None or c.type.value == kind)
    ]


def _members(components, parent_id, kind=None):
    return [
        c
        for c in components
        if c.parent_component == parent_id and (kind is None or c.type.value == kind)
    ]


def test_anonymous_class_methods_are_not_members_of_the_enclosing_class():
    _, _, kb = _analyze()
    orders = _by_name(kb.components, "Orders", "class")[0]

    own_methods = _members(kb.components, orders.id, "method")
    assert {c.get_simple_name() for c in own_methods} == {"toString", "audit"}
    assert not any(c.get_simple_name() == "run" for c in own_methods)

    # The anonymous class is a component of its own, owning what it declares.
    anonymous = _members(kb.components, orders.id, "class")
    assert len(anonymous) == 1
    assert anonymous[0].get_simple_name() == "Orders$1"
    assert {c.get_simple_name() for c in _members(kb.components, anonymous[0].id, "method")} == {
        "run",
        "toString",
    }


def test_anonymous_method_with_the_name_of_an_own_method_keeps_the_plain_id():
    _, _, kb = _analyze()
    orders = _by_name(kb.components, "Orders", "class")[0]
    anonymous = _members(kb.components, orders.id, "class")[0]

    own_to_string = next(
        c for c in _members(kb.components, orders.id, "method") if c.get_simple_name() == "toString"
    )
    # No overload hash: the anonymous declare is a different class's method.
    assert own_to_string.id == f"{orders.id}.toString"
    assert "#" not in own_to_string.id

    anonymous_to_string = next(
        c
        for c in _members(kb.components, anonymous.id, "method")
        if c.get_simple_name() == "toString"
    )
    assert anonymous_to_string.id == f"{anonymous.id}.toString"
    assert anonymous_to_string.id != own_to_string.id


def test_enum_constant_body_methods_hang_off_the_constant():
    _, _, kb = _analyze()
    status = _by_name(kb.components, "Status", "enum")[0]

    terminal = _members(kb.components, status.id, "method")
    assert len(terminal) == 1
    assert terminal[0].get_simple_name() == "terminal"
    assert terminal[0].id == f"{status.id}.terminal"
    assert "#" not in terminal[0].id

    constants = {c.get_simple_name(): c for c in _members(kb.components, status.id, "constant")}
    assert set(constants) == {"OPEN", "CLOSED"}
    overrides = _members(kb.components, constants["OPEN"].id, "method")
    assert [(c.get_simple_name(), c.parent_component) for c in overrides] == [
        ("terminal", constants["OPEN"].id)
    ]
    closed_overrides = _members(kb.components, constants["CLOSED"].id, "method")
    assert [c.get_simple_name() for c in closed_overrides] == ["terminal"]
    # The two overrides are not overloads of the abstract method, and of each other.
    assert len({terminal[0].id, overrides[0].id, closed_overrides[0].id}) == 3


def test_calls_inside_the_anonymous_body_stay_attributable():
    _, _, kb = _analyze()
    orders = _by_name(kb.components, "Orders", "class")[0]
    anonymous = _members(kb.components, orders.id, "class")[0]
    run = next(
        c for c in _members(kb.components, anonymous.id, "method") if c.get_simple_name() == "run"
    )
    audit = next(
        c for c in _members(kb.components, orders.id, "method") if c.get_simple_name() == "audit"
    )

    catalog = ComponentCatalog()
    for component in kb.components:
        catalog.add_component(component)
    graph = FlowAnalyzer(catalog).build_call_graph(kb.components)
    assert graph[run.id] == [audit.id]


def test_field_receiver_call_binds_to_the_class_method_in_both_file_orders():
    for reverse_files in (False, True):
        _, analyzer, kb = _analyze(reverse_files=reverse_files)
        orders = _by_name(kb.components, "Orders", "class")[0]
        own_to_string = next(
            c
            for c in _members(kb.components, orders.id, "method")
            if c.get_simple_name() == "toString"
        )
        anonymous = _members(kb.components, orders.id, "class")[0]
        anonymous_to_string = next(
            c
            for c in _members(kb.components, anonymous.id, "method")
            if c.get_simple_name() == "toString"
        )
        title = _by_name(kb.components, "title", "method")[0]

        catalog = ComponentCatalog()
        for component in kb.components:
            catalog.add_component(component)
        graph = FlowAnalyzer(catalog).build_call_graph(
            kb.components, tree_cache=analyzer.take_parsed_trees()
        )

        assert graph[title.id] == [own_to_string.id], reverse_files
        assert anonymous_to_string.id not in graph[title.id], reverse_files


def test_v1_indexing_is_unchanged():
    _, _, kb = _analyze(scheme=IdScheme.V1_STEM)
    orders = _by_name(kb.components, "Orders", "class")[0]

    # Legacy: the anonymous body's methods stay members of the enclosing class,
    # the enum constant bodies are not components, and V1 never disambiguates.
    assert {c.get_simple_name() for c in _members(kb.components, orders.id, "method")} == {
        "toString",
        "run",
        "audit",
    }
    assert not _members(kb.components, orders.id, "class")
    status = _by_name(kb.components, "Status", "enum")[0]
    assert not _members(kb.components, status.id, "constant")
