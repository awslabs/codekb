"""A TS/JS ``this.m()`` call reaches its own class chain, and a bare call to a
parameter does not reach a closure with the same name.

The TS and JS parsers record ``this.validate()`` verbatim as the call name
``this.validate``, and no lookup key existed for it, so every such call in a
class method had no edge at all. The receiver is the caller's own object, so the
target is the method its class provides, then the one inherited through
``extends``; a base class outside the repository ends the chain.

The second problem is the same lookup #29 reports for Python. A function
defined inside another function used to be indexed at module level in
TypeScript, so a bare call to a parameter such as ``cb()`` in ``run(cb)`` bound
to an unrelated closure named ``cb`` in another file. The TypeScript parser now
records the enclosing function as the parent, as the JavaScript parser already
does, and a component with a function parent gets no repository-wide name.
"""

from pathlib import Path
from typing import Dict, List

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.file_utils import FileScanner
from src.core.models import IdScheme
from src.flow.flow_analyzer import FlowAnalyzer


def _call_graph(root: Path, files: Dict[str, str], *, reverse: bool) -> Dict[str, List[str]]:
    """Index a tree of sources, build its call graph, and name every edge.

    Files are handed to the analyzer in sorted order and in reversed order,
    which is the file-order dependence the issue reports.
    """
    for relative, body in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    scanned = sorted(FileScanner().scan_directory(root), reverse=reverse)
    catalog = ComponentCatalog(None)
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(root, "space", id_scheme=IdScheme.V1_STEM, files=scanned)
    graph = FlowAnalyzer(catalog).build_call_graph(
        kb.components, tree_cache=analyzer.take_parsed_trees()
    )
    by_id = {component.id: component for component in kb.components}

    def where(component_id: str) -> str:
        component = by_id[component_id]
        relative = component.file_path.relative_to(root)
        return f"{relative}:{component_id.split('::', 1)[1]}"

    return {
        where(caller): sorted(where(callee) for callee in callees)
        for caller, callees in graph.items()
        if callees
    }


# The issue's fixture. `run`'s `cb` is its parameter; `outer`'s `cb` is its own
# closure. `PaymentService.validate` must never be the target of the `this` call.
_TS_ORDERS = """\
export class OrderService {
  place(): string {
    return this.validate();
  }
  validate(): string {
    return "order ok";
  }
}
export function run(cb: () => number): number {
  return cb();
}
"""

_TS_PAYMENTS = """\
export class PaymentService {
  validate(): string {
    return "payment ok";
  }
}
export function outer(): number {
  const cb = () => 1;
  return cb();
}
"""

_JS_ORDERS = """\
class OrderService {
  place() {
    return this.validate();
  }
  validate() {
    return "order ok";
  }
}
function run(cb) {
  return cb();
}
"""

_JS_PAYMENTS = """\
class PaymentService {
  validate() {
    return "payment ok";
  }
}
function outer() {
  const cb = () => 1;
  return cb();
}
"""


@pytest.mark.parametrize("reverse", [False, True])
def test_typescript_this_call_resolves_in_either_file_order(tmp_path, reverse):
    graph = _call_graph(
        tmp_path,
        {"orders.ts": _TS_ORDERS, "payments.ts": _TS_PAYMENTS},
        reverse=reverse,
    )

    # `PaymentService.validate` has the same name and must not win, so the
    # exact target is asserted rather than a membership.
    assert graph["orders.ts:orders.OrderService.place"] == [
        "orders.ts:orders.OrderService.validate"
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_typescript_bare_call_to_a_parameter_has_no_edge(tmp_path, reverse):
    graph = _call_graph(
        tmp_path,
        {"orders.ts": _TS_ORDERS, "payments.ts": _TS_PAYMENTS},
        reverse=reverse,
    )

    # The closure is nested in the function that declares it, so `outer`
    # reaches it by that scope, and `run`'s parameter reaches nothing.
    assert graph["payments.ts:payments.outer"] == ["payments.ts:payments.outer.cb"]
    assert "orders.ts:orders.run" not in graph


@pytest.mark.parametrize("reverse", [False, True])
def test_javascript_this_call_resolves_in_either_file_order(tmp_path, reverse):
    graph = _call_graph(
        tmp_path,
        {"orders.js": _JS_ORDERS, "payments.js": _JS_PAYMENTS},
        reverse=reverse,
    )

    assert graph["orders.js:orders.OrderService.place"] == [
        "orders.js:orders.OrderService.validate"
    ]


@pytest.mark.parametrize("reverse", [False, True])
def test_javascript_bare_call_to_a_parameter_has_no_edge(tmp_path, reverse):
    graph = _call_graph(
        tmp_path,
        {"orders.js": _JS_ORDERS, "payments.js": _JS_PAYMENTS},
        reverse=reverse,
    )

    assert graph["payments.js:payments.outer"] == ["payments.js:payments.outer.cb"]
    assert "orders.js:orders.run" not in graph


_TS_BASE = """\
export class BaseService {
  record(): string {
    return "recorded";
  }
  validate(): string {
    return "base ok";
  }
}
"""

_TS_CHILD = """\
import { BaseService } from "./base";
export class ChildService extends BaseService {
  place(): string {
    return this.record();
  }
  check(): string {
    return this.validate();
  }
  validate(): string {
    return "own ok";
  }
}
class MissingBaseChild extends ExternalBase {
  place(): string {
    return this.record();
  }
}
"""


@pytest.mark.parametrize("reverse", [False, True])
def test_this_call_reaches_an_inherited_method_but_leaves_the_repository(tmp_path, reverse):
    graph = _call_graph(tmp_path, {"base.ts": _TS_BASE, "child.ts": _TS_CHILD}, reverse=reverse)

    # `record` is declared only on the base class.
    assert graph["child.ts:child.ChildService.place"] == ["base.ts:base.BaseService.record"]
    # An own method shadows the inherited one of the same name.
    assert graph["child.ts:child.ChildService.check"] == ["child.ts:child.ChildService.validate"]
    # `ExternalBase` is not indexed, so the chain stops and `record` is not
    # reached from a class outside the repository.
    assert "child.ts:child.MissingBaseChild.place" not in graph


_TS_AMBIGUOUS_BASE_ONE = """\
export class DuplicateBase {
  inherited(): string {
    return "one";
  }
}
"""

_TS_AMBIGUOUS_BASE_TWO = """\
export class DuplicateBase {
  inherited(): string {
    return "two";
  }
}
"""

_TS_AMBIGUOUS_SUB = """\
import { DuplicateBase } from "./one";
export class Sub extends DuplicateBase {
  use(): string {
    return this.inherited();
  }
}
"""


@pytest.mark.parametrize("reverse", [False, True])
def test_this_call_does_not_pick_between_two_classes_of_the_base_name(tmp_path, reverse):
    graph = _call_graph(
        tmp_path,
        {
            "one.ts": _TS_AMBIGUOUS_BASE_ONE,
            "two.ts": _TS_AMBIGUOUS_BASE_TWO,
            "sub.ts": _TS_AMBIGUOUS_SUB,
        },
        reverse=reverse,
    )

    # Two unrelated classes share the base name, so neither is the receiver's
    # base: the chain ends rather than bind to one of them.
    assert "sub.ts:sub.Sub.use" not in graph


_TS_ARROW = """\
export class Runner {
  execute(): string {
    const step = (): string => this.compute();
    return step();
  }
  compute(): string {
    return "ok";
  }
}
"""


@pytest.mark.parametrize("reverse", [False, True])
def test_this_call_inside_an_arrow_function_in_a_method(tmp_path, reverse):
    graph = _call_graph(tmp_path, {"runner.ts": _TS_ARROW}, reverse=reverse)

    # `this` inside the arrow is the method's object, so the class chain applies.
    assert graph["runner.ts:runner.Runner.execute.step"] == ["runner.ts:runner.Runner.compute"]
    assert graph["runner.ts:runner.Runner.execute"] == ["runner.ts:runner.Runner.execute.step"]
