"""A method reference is a call site of the method it names.

`doOnNext(this::validate)` and `map(::label)` pass a method as a value; the
stream or callback that receives it calls the method, possibly later. The call
graph records the same "may call" edge such a call in a lambda body already
gives its enclosing method.
"""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.flow.flow_analyzer import FlowAnalyzer

JAVA_FILES = {
    "Orders.java": """\
package shop;

import java.util.List;
import java.util.function.Consumer;

public class Orders {
    public List<String> labels(List<Integer> ids) {
        return ids.stream().map(this::label).map(Orders::upper).toList();
    }

    public String first(List<Integer> ids) {
        return label(ids.get(0));
    }

    public void register(List<String> ids, Consumer<String> sink) {
        ids.forEach(sink::accept);
    }

    String label(Integer id) { return "order-" + id; }

    static String upper(String s) { return s.toUpperCase(); }
}
""",
    "Shipping.java": """\
package shop;

import java.util.List;
import java.util.function.Supplier;

public class Shipping extends Orders {
    public void notifyAll(List<Integer> ids) {
        ids.forEach(super::label);
    }

    public Supplier<Shipping> maker() {
        return Shipping::new;
    }
}
""",
}

KOTLIN_FILES = {
    "Labels.kt": """\
package shop

class Labels {
    fun labels(ids: List<Int>): List<String> = ids.map(::label).map(this::upper)

    fun first(ids: List<Int>): String = label(ids.first())

    fun formats(ids: List<Int>): List<String> = ids.map(Formatter::format)

    fun slugs(ids: List<Int>): List<String> = ids.map(::slug)

    fun label(id: Int): String = "order-$id"

    fun upper(s: String): String = s.uppercase()
}

class Formatter {
    fun format(id: Int): String = "id-$id"
}

fun slug(id: Int): String = "s-$id"
""",
}


def _call_graph(root: Path, files: dict[str, str], *, reverse: bool) -> dict[str, list[str]]:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    catalog = ComponentCatalog(None)
    kb = CodeAnalyzer(catalog).analyze_directory(root, "space")
    components = sorted(kb.components, key=lambda c: str(c.file_path), reverse=reverse)
    flow = FlowAnalyzer(catalog)
    flow.build_call_graph(components)
    by_id = {c.id: c for c in components}

    def where(cid: str) -> str:
        comp = by_id[cid]
        return f"{comp.file_path.relative_to(root)}:{cid.split('.', 1)[1]}"

    return {
        where(caller): sorted({where(callee) for callee, _ in calls})
        for caller, calls in flow._call_graph.items()
        if calls
    }


@pytest.mark.parametrize("reverse", [False, True])
def test_java_method_references_are_call_sites(tmp_path, reverse):
    graph = _call_graph(tmp_path, JAVA_FILES, reverse=reverse)

    # The direct call in the same method is still there.
    assert graph["Orders.java:Orders.first"] == ["Orders.java:Orders.label"]
    assert graph["Orders.java:Orders.labels"] == [
        "Orders.java:Orders.label",
        "Orders.java:Orders.upper",
    ]
    # `super::m` names the inherited method the enclosing class does not declare.
    assert graph["Shipping.java:Shipping.notifyAll"] == ["Orders.java:Orders.label"]

    # A constructor reference names a class, not a declared method.
    assert "Shipping.java:Shipping.maker" not in graph
    # A variable receiver of unknown type is not given an edge.
    assert "Orders.java:Orders.register" not in graph


@pytest.mark.parametrize("reverse", [False, True])
def test_kotlin_method_references_are_call_sites(tmp_path, reverse):
    graph = _call_graph(tmp_path, KOTLIN_FILES, reverse=reverse)

    assert graph["Labels.kt:Labels.first"] == ["Labels.kt:Labels.label"]
    assert graph["Labels.kt:Labels.labels"] == [
        "Labels.kt:Labels.label",
        "Labels.kt:Labels.upper",
    ]
    # `Type::member` names the method of that type.
    assert graph["Labels.kt:Labels.formats"] == ["Labels.kt:Formatter.format"]
    # A bare `::m` names a top-level function.
    assert graph["Labels.kt:Labels.slugs"] == ["Labels.kt:slug"]
