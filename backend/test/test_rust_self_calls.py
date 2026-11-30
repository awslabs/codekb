"""A Rust `self.m()` call reaches the caller's type, not whichever type happens
to declare that method name.

The Rust parser records `self.m()` and `Self::m()` as `self.m` / `Self.m`. One
global lookup key for that name binds every such call in the space to the last
indexed method, so the target changes with file order and can be a method of an
unrelated type. The call must resolve on the caller's type first — a method of
any of its `impl` blocks, inherent or trait — and then on a default method of a
trait that type implements.
"""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.file_utils import FileScanner
from src.flow.flow_analyzer import FlowAnalyzer

# `audit` is declared on OrderService and on an unrelated class. `check` is
# implemented on OrderService through a trait whose signature also declares it.
# `validate`/`within_limit` are only default methods of that trait, so they are
# reachable through the trait. `absent` exists only on an unrelated class, so
# that call must stay unresolved.
FILES = {
    "orders.rs": """\
pub trait Validate {
    fn check(&self) -> bool;

    fn validate(&self) -> bool {
        self.within_limit()
    }

    fn within_limit(&self) -> bool {
        true
    }
}

pub struct OrderService;

impl OrderService {
    pub fn place(&self) -> bool {
        self.audit() && self.check() && self.validate() && Self::helper()
    }

    fn audit(&self) -> bool {
        true
    }

    fn helper() -> bool {
        true
    }

    pub fn probe(&self) -> bool {
        self.absent()
    }
}

impl Validate for OrderService {
    fn check(&self) -> bool {
        self.audit()
    }
}
""",
    "payments.rs": """\
pub struct PaymentService;

impl PaymentService {
    pub fn audit(&self) -> bool {
        true
    }

    pub fn absent(&self) -> bool {
        true
    }
}
""",
}


def _call_graph(
    root: Path, files_map: dict[str, str], *, reverse: bool
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """Map each caller to its callees as `(type, method)` pairs."""
    for rel, body in files_map.items():
        (root / rel).write_text(body)
    files = sorted(FileScanner().scan_directory(root), reverse=reverse)
    catalog = ComponentCatalog(None)
    kb = CodeAnalyzer(catalog).analyze_directory(root, "space", files=files)
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(kb.components)
    by_id = {comp.id: comp for comp in kb.components}

    def where(component_id: str) -> tuple[str, str]:
        component = by_id[component_id]
        parent = by_id.get(component.parent_component)
        if parent is not None:
            type_name = parent.get_simple_name()
        else:
            # An impl block outside the type's file addresses it by a parent id
            # no component carries; its last segment is still the type name.
            type_name = component.parent_component.rsplit(".", 1)[-1].split()[-1]
        return type_name, component.get_simple_name()

    return {
        where(caller): sorted({where(callee) for callee, _ in calls})
        for caller, calls in analyzer._call_graph.items()
        if calls
    }


FILES_ACROSS_FILES = {
    "types.rs": """\
pub struct OrderService;
""",
    "traits.rs": """\
pub trait Validate {
    fn validate(&self) -> bool {
        self.limit() > 0
    }

    fn limit(&self) -> i32 {
        10
    }
}
""",
    "service_impl.rs": """\
impl OrderService {
    pub fn place(&self) -> bool {
        self.validate() && self.own()
    }

    fn own(&self) -> bool {
        true
    }
}

impl Validate for OrderService {}
""",
    "payments.rs": """\
pub struct PaymentService;

impl PaymentService {
    pub fn validate(&self) -> bool {
        false
    }
}
""",
}


def _cross_file_call_graph(
    root: Path, *, reverse: bool
) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """Map each caller to its callees when the impl, type and trait live apart."""
    return _call_graph(root, FILES_ACROSS_FILES, reverse=reverse)


@pytest.mark.parametrize("reverse", [False, True])
def test_self_call_resolves_through_the_callers_type(tmp_path, reverse):
    graph = _call_graph(tmp_path, FILES, reverse=reverse)

    # The own impl block, the trait implementation the type declares, a default
    # method of the trait the type implements, and `Self::` all resolve.
    assert graph[("OrderService", "place")] == [
        ("OrderService", "audit"),
        ("OrderService", "check"),
        ("OrderService", "helper"),
        ("Validate", "validate"),
    ]
    # A trait's signature is not a target; the implementation on the type is.
    assert ("Validate", "check") not in graph[("OrderService", "place")]
    # An unrelated type declaring the same method names is never a target.
    assert not any(
        class_name == "PaymentService" for class_name, _ in graph[("OrderService", "place")]
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_trait_default_and_trait_impl_calls_stay_in_the_chain(tmp_path, reverse):
    graph = _call_graph(tmp_path, FILES, reverse=reverse)

    # A trait default method calls another default method of the same trait.
    assert graph[("Validate", "validate")] == [("Validate", "within_limit")]
    # A method of `impl Trait for Type` resolves on the implementing type.
    assert graph[("OrderService", "check")] == [("OrderService", "audit")]


@pytest.mark.parametrize("reverse", [False, True])
def test_self_call_with_no_target_in_the_type_has_no_edge(tmp_path, reverse):
    graph = _call_graph(tmp_path, FILES, reverse=reverse)

    # `absent` exists only on an unrelated type, so `self.absent()` has no edge.
    assert ("OrderService", "probe") not in graph


@pytest.mark.parametrize("reverse", [False, True])
def test_self_call_resolves_when_impl_type_and_trait_are_in_other_files(tmp_path, reverse):
    graph = _cross_file_call_graph(tmp_path, reverse=reverse)

    # The type is declared in another file and so is the trait, whose impl is
    # empty here: the default method is still the target.
    assert graph[("OrderService", "place")] == [
        ("OrderService", "own"),
        ("Validate", "validate"),
    ]
    # The trait's default method finds a default method of the same trait.
    assert graph[("Validate", "validate")] == [("Validate", "limit")]
