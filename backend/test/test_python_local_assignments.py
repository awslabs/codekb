"""A local a Python function never calls is a variable, whatever its value is named.

``_is_function_reference`` types an assignment as a function when the text of
its value contains ``method``, ``func``, ``handler``, ``process`` and the like.
Inside a function body that turned plain locals into method components:
``digest_method = self.default_digest_method``, ``method = request.method``
(a string) and ``name = expr.func.id`` (the receiver alone matched). A local
the function calls, or a name it declares ``global`` or ``nonlocal``, keeps
that rule, so the call graph sees it as before.
"""

import re
import time
from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import ComponentType
from src.core.tree_sitter_wrapper import TreeSitterWrapper
from src.flow.flow_analyzer import FlowAnalyzer


def _types(tmp_path: Path, source: str) -> dict:
    path = tmp_path / "mod.py"
    path.write_text(source)
    result = TreeSitterWrapper().parse_file(path, "python")
    # `mod.Signer.x` (V1 ids) or `mod<hash>.Signer.x` (V2 ids) -> `Signer.x`
    return {re.sub(r"^.*?mod(<\w+>)?\.", "", c.id): c.type for c in result.components}


@pytest.mark.parametrize(
    "value",
    [
        "self.default_digest_method",
        "request.method",
        "expr.func.id",
        "self.on_error_handler",
        "callback",
        "self.processed",
    ],
)
def test_a_local_assigned_from_a_name_is_a_variable(tmp_path, value):
    types = _types(
        tmp_path,
        "class Signer:\n"
        "    def __init__(self, request, expr, callback):\n"
        f"        local = {value}\n",
    )
    assert types["Signer.__init__.local"] == ComponentType.VARIABLE


def test_the_reported_reassigned_parameter_is_a_variable(tmp_path):
    types = _types(
        tmp_path,
        "class Signer:\n"
        "    default_digest_method = None\n"
        "\n"
        "    def __init__(self, digest_method=None):\n"
        "        if digest_method is None:\n"
        "            digest_method = self.default_digest_method\n",
    )
    assert types["Signer.__init__.digest_method"] == ComponentType.VARIABLE
    assert types["Signer.default_digest_method"] == ComponentType.VARIABLE


def test_a_local_lambda_is_still_callable(tmp_path):
    types = _types(
        tmp_path,
        "def outer():\n    key = lambda item: item.id\n    return key\n",
    )
    # Unchanged: a callable with a parent component is typed as a method.
    assert types["outer.key"] == ComponentType.METHOD


def test_assignments_outside_a_function_body_keep_the_existing_rule(tmp_path):
    types = _types(
        tmp_path,
        "def click_handler():\n    pass\n"
        "\n"
        "on_click = click_handler\n"
        "\n"
        "class Button:\n"
        "    on_press = click_handler\n",
    )
    assert types["on_click"] == ComponentType.FUNCTION
    assert types["Button.on_press"] == ComponentType.METHOD


@pytest.mark.parametrize(
    "name, body",
    [
        ("step", "    step = self.process\n    step()\n"),
        ("STEP", "    STEP = callback\n    STEP()\n"),
        ("step", "    step = self.process\n\n    def later():\n        step()\n\n    return later\n"),
        ("step", "    global step\n    step = callback\n"),
    ],
    ids=["called", "upper-case", "called-from-a-nested-def", "global"],
)
def test_a_local_that_may_be_called_keeps_the_name_check(tmp_path, name, body):
    types = _types(tmp_path, "def run(self, callback):\n" + body)

    assert types[f"run.{name}"] == ComponentType.METHOD


def test_a_nonlocal_name_keeps_the_name_check(tmp_path):
    types = _types(
        tmp_path,
        "def run(callback):\n"
        "    step = None\n"
        "\n"
        "    def set_step():\n"
        "        nonlocal step\n"
        "        step = callback\n"
        "\n"
        "    return set_step\n",
    )

    assert types["run.set_step.step"] == ComponentType.METHOD


def _flow_of(tmp_path, source):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "job.py").write_text(source)
    catalog = ComponentCatalog()
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(root, "py-test")
    flow = FlowAnalyzer(catalog)
    flow.build_call_graph(kb.components, tree_cache=analyzer.take_parsed_trees())
    return flow, {c.get_simple_name(): c.id for c in kb.components}


def test_a_called_local_stays_on_the_path_and_can_be_traced(tmp_path):
    flow, ids = _flow_of(
        tmp_path,
        "class Job:\n"
        "    def process(self):\n"
        "        pass\n"
        "\n"
        "    def run(self):\n"
        "        step = self.process\n"
        "        step()\n",
    )

    assert flow.find_dependency_path(ids["run"], ids["step"]) == [ids["run"], ids["step"]]
    assert flow.trace_execution_flow(ids["step"]).flow_steps == []
    assert flow.analyze_dependencies(ids["step"]).dependents == [ids["run"]]


def test_a_global_assigned_from_a_callable_name_is_still_reached(tmp_path):
    flow, ids = _flow_of(
        tmp_path,
        "def callback():\n    pass\n\n\ndef dispatch():\n    on_event()\n\n\n"
        "def init():\n    global on_event\n    on_event = callback\n",
    )

    assert flow.find_dependency_path(ids["dispatch"], ids["on_event"]) == [
        ids["dispatch"],
        ids["on_event"],
    ]


@pytest.mark.parametrize(
    "other_binding",
    [
        "            def handler(event):\n                return event\n",
        "            handler = lambda event: event\n",
    ],
    ids=["nested def", "lambda"],
)
def test_a_name_also_bound_to_a_function_keeps_its_ids(tmp_path, other_binding):
    """Retyping the local would move the other binding from ``handler#<hash>``
    to ``handler``, and a refresh would see an unchanged function as new."""
    (tmp_path / "mod.py").write_text(
        "class App:\n"
        "    def setup(self):\n"
        "        handler = self.default_handler\n"
        "        if handler is None:\n"
        f"{other_binding}"
        "        register(handler)\n"
    )
    # The analyzer, not the parser alone, tells same-named ids apart.
    kb = CodeAnalyzer(ComponentCatalog()).analyze_directory(tmp_path, "py-test")

    found = [(c.id, c.type) for c in kb.components if "App.setup.handler" in c.id]
    assert len(found) == 2, found
    assert all(re.search(r"App\.setup\.handler#[0-9a-f]{4}$", i) for i, _ in found), found
    assert {kind for _, kind in found} == {ComponentType.METHOD}


def test_many_retyped_locals_in_one_function_parse_quickly(tmp_path):
    """The names a def calls are collected once, not once per assignment."""
    lines = ["def configure(app, registry):"]
    for i in range(1000):
        lines += [f"    route_handler_{i} = registry.handler_{i}", f"    app.add(route_handler_{i})"]
    source = "\n".join(lines) + "\n"

    start = time.perf_counter()
    types = _types(tmp_path, source)
    elapsed = time.perf_counter() - start

    assert types["configure.route_handler_999"] == ComponentType.VARIABLE
    assert elapsed < 4, f"parsing took {elapsed:.1f}s"
