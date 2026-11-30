"""A PHP `$this->m()` call reaches its own class chain, not whichever class
happens to declare that method name.

The PHP parser records `$this->m()`, `self::m()` and `static::m()` as the same
call name, `self.m`. One global lookup key for that name binds every such call
in the space to the last indexed method, so the target changes with file order
and can be an unrelated class. The call must resolve on the caller's class
first, then on its traits, then on its parent classes; a global method with the
same name must never win.
"""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.file_utils import FileScanner
from src.flow.flow_analyzer import FlowAnalyzer

# `validate` is declared on OrderService, its parent, its interface, and an
# unrelated class. Only the class's own declaration is the target. `record`
# lives on the parent class, `log` on a trait, and `audit` only on an unrelated
# class, so that call must stay unresolved.
FILES = {
    "OrderService.php": """\
<?php
class OrderService extends BaseService implements Contract {
    use Loggable;

    public function place() {
        $checked = $this->validate();
        $recorded = $this->record();
        $logged = $this->log();
        $audited = $this->audit();
        return [$checked, $recorded, $logged, $audited];
    }

    public function staticCheck() {
        $own = self::validate();
        $late = static::validate();
        return $own . $late;
    }

    public function validate() {
        return "order ok";
    }
}
""",
    "BaseService.php": """\
<?php
class BaseService {
    public function record() {
        return "recorded";
    }

    public function validate() {
        return "base ok";
    }
}
""",
    "Loggable.php": """\
<?php
trait Loggable {
    public function log() {
        return "logged";
    }
}
""",
    "Contract.php": """\
<?php
interface Contract {
    public function validate();
}
""",
    "PaymentService.php": """\
<?php
class PaymentService {
    public function validate() {
        return "payment ok";
    }

    public function audit() {
        return "audited";
    }
}
""",
}


def _call_graph(root: Path, *, reverse: bool) -> dict[tuple[str, str], list[tuple[str, str]]]:
    """Map each caller to its callees as `(class, method)` pairs."""
    for rel, body in FILES.items():
        (root / rel).write_text(body)
    files = sorted(FileScanner().scan_directory(root), reverse=reverse)
    catalog = ComponentCatalog(None)
    kb = CodeAnalyzer(catalog).analyze_directory(root, "space", files=files)
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(kb.components)
    by_id = {comp.id: comp for comp in kb.components}

    def where(component_id: str) -> tuple[str, str]:
        component = by_id[component_id]
        return by_id[component.parent_component].get_simple_name(), component.get_simple_name()

    return {
        where(caller): sorted({where(callee) for callee, _ in calls})
        for caller, calls in analyzer._call_graph.items()
        if calls
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_this_call_resolves_through_the_caller_chain(tmp_path, reverse):
    graph = _call_graph(tmp_path, reverse=reverse)

    # The class's own method wins over the base class and the interface that
    # declare the same name; the parent's method and the trait's method are
    # reachable through the chain.
    assert graph[("OrderService", "place")] == [
        ("BaseService", "record"),
        ("Loggable", "log"),
        ("OrderService", "validate"),
    ]
    # An unrelated class declaring `validate`/`audit` is never a target.
    assert not any(
        class_name == "PaymentService" for class_name, _ in graph[("OrderService", "place")]
    )
    # `$this->audit()` has no target in the chain, so it contributes no edge.
    assert ("PaymentService", "audit") not in graph[("OrderService", "place")]


@pytest.mark.parametrize("reverse", [False, True])
def test_self_and_static_calls_use_the_same_resolution(tmp_path, reverse):
    graph = _call_graph(tmp_path, reverse=reverse)

    assert graph[("OrderService", "staticCheck")] == [("OrderService", "validate")]
