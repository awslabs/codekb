"""A bare call in a class method reaches that class (or a supertype), not another class."""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.flow.flow_analyzer import FlowAnalyzer

# The two classes share the method name; PaymentService is declared first, so a
# first-wins lookup binds the bare call in OrderService to the wrong class.
JAVA_SHADOW = {
    "Orders.java": (
        "class PaymentService {\n"
        "    String validate() {\n"
        '        return "payment ok";\n'
        "    }\n"
        "}\n"
        "\n"
        "class OrderService {\n"
        "    String place() {\n"
        "        return validate();\n"
        "    }\n"
        "\n"
        "    String validate() {\n"
        '        return "order ok";\n'
        "    }\n"
        "}\n"
    )
}

# Ruby had no own-class lookup at all, so the target followed the file order.
RUBY_SHADOW = {
    "orders.rb": (
        "class OrderService\n"
        "  def place\n"
        "    validate()\n"
        '    "order ok"\n'
        "  end\n"
        "\n"
        "  def validate\n"
        "    true\n"
        "  end\n"
        "end\n"
    ),
    "payments.rb": "class PaymentService\n  def validate\n    false\n  end\nend\n",
}

JAVA_INHERITED = {
    "Base.java": 'class Base {\n    String validate() {\n        return "base";\n    }\n}\n',
    "Child.java": "class Child extends Base {\n    String place() {\n        return validate();\n    }\n}\n",
}

RUBY_INCLUDED = {
    "validations.rb": "module Validations\n  def validate\n    true\n  end\nend\n",
    "orders.rb": (
        "class OrderService\n"
        "  include Validations\n"
        "\n"
        "  def place\n"
        "    validate()\n"
        '    "order ok"\n'
        "  end\n"
        "end\n"
    ),
}

JAVA_UNRELATED = {
    "One.java": "class One {\n    String run() {\n        return missing();\n    }\n}\n",
    "Two.java": 'class Two {\n    String missing() {\n        return "two";\n    }\n}\n',
}

# The first-wins key for `delay` is a field; a bare call must not link to it.
JAVA_FIELD = {
    "Report.java": "class Report {\n    String title() {\n        return delay();\n    }\n}\n",
    "Loader.java": "class Loader {\n    private long delay = 100;\n}\n",
}


def _call_graph(root: Path, files: dict[str, str], *, reverse: bool) -> dict[str, list[str]]:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    catalog = ComponentCatalog(None)
    kb = CodeAnalyzer(catalog).analyze_directory(root, "space")
    components = sorted(kb.components, key=lambda c: str(c.file_path), reverse=reverse)
    analyzer = FlowAnalyzer(catalog)
    analyzer.build_call_graph(components)
    by_id = {c.id: c for c in components}

    def where(cid: str) -> str:
        comp = by_id[cid]
        return f"{comp.file_path.relative_to(root)}:{cid.split('.', 1)[1]}"

    return {
        where(caller): [where(callee) for callee, _ in calls]
        for caller, calls in analyzer._call_graph.items()
        if calls
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_java_bare_call_reaches_the_callers_own_class(tmp_path, reverse):
    graph = _call_graph(tmp_path, JAVA_SHADOW, reverse=reverse)

    assert graph["Orders.java:OrderService.place"] == ["Orders.java:OrderService.validate"]


@pytest.mark.parametrize("reverse", [False, True])
def test_ruby_bare_call_reaches_the_callers_own_class(tmp_path, reverse):
    graph = _call_graph(tmp_path, RUBY_SHADOW, reverse=reverse)

    assert graph["orders.rb:OrderService.place"] == ["orders.rb:OrderService.validate"]


@pytest.mark.parametrize("reverse", [False, True])
def test_bare_call_reaches_an_inherited_method(tmp_path, reverse):
    graph = _call_graph(tmp_path, JAVA_INHERITED, reverse=reverse)

    assert graph["Child.java:Child.place"] == ["Base.java:Base.validate"]


@pytest.mark.parametrize("reverse", [False, True])
def test_ruby_bare_call_reaches_an_included_module(tmp_path, reverse):
    graph = _call_graph(tmp_path, RUBY_INCLUDED, reverse=reverse)

    assert graph["orders.rb:OrderService.place"] == ["validations.rb:Validations.validate"]


@pytest.mark.parametrize("reverse", [False, True])
def test_bare_call_to_a_name_the_class_does_not_define_has_no_edge(tmp_path, reverse):
    graph = _call_graph(tmp_path, JAVA_UNRELATED, reverse=reverse)

    assert "One.java:One.run" not in graph


def test_bare_call_to_a_field_has_no_edge(tmp_path):
    graph = _call_graph(tmp_path, JAVA_FIELD, reverse=False)

    assert "Report.java:Report.title" not in graph
