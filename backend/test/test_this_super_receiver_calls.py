"""An explicit `this.m()` / `this->m()` / `super.m()` call reaches its method.

The parsers keep the receiver in the call name (`this.validate`), and no lookup
key names it, so these calls had no edge while the bare `validate()` did. The
resolver now reads the caller's own class and the base types declared in its
syntax tree: `this` looks in the class first, `super` starts at the bases, and a
base the repository does not declare stops the walk instead of guessing a target
elsewhere.
"""

from pathlib import Path

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.file_utils import FileScanner
from src.flow.flow_analyzer import FlowAnalyzer

# One fixture per language: the same method called through `this` and bare, so
# the test asserts the two forms reach the same component.
THIS_FIXTURES = {
    "cpp": {
        "orders.cpp": (
            "#include <string>\n"
            "class OrderService {\n"
            "public:\n"
            "  std::string place() { return this->validate(); }\n"
            "  std::string placeBare() { return validate(); }\n"
            '  std::string validate() { return "order ok"; }\n'
            "};\n"
        )
    },
    "java": {
        "OrderService.java": (
            "public class OrderService {\n"
            "    public String place() {\n"
            "        return this.validate();\n"
            "    }\n"
            "    public String placeBare() {\n"
            "        return validate();\n"
            "    }\n"
            "    public String validate() {\n"
            '        return "order ok";\n'
            "    }\n"
            "}\n"
        )
    },
    "kotlin": {
        "Orders.kt": (
            "class OrderService {\n"
            "    fun place(): String = this.validate()\n"
            "    fun placeBare(): String = validate()\n"
            '    fun validate(): String = "order ok"\n'
            "}\n"
        )
    },
    "csharp": {
        "OrderService.cs": (
            "public class OrderService\n"
            "{\n"
            "    public string Place()\n"
            "    {\n"
            "        return this.Validate();\n"
            "    }\n"
            "    public string PlaceBare()\n"
            "    {\n"
            "        return Validate();\n"
            "    }\n"
            "    public string Validate()\n"
            "    {\n"
            '        return "order ok";\n'
            "    }\n"
            "}\n"
        )
    },
    "dart": {
        "orders.dart": (
            "class OrderService {\n"
            "  String place() => this.validate();\n"
            "  String placeBare() => validate();\n"
            '  String validate() => "order ok";\n'
            "}\n"
        )
    },
}

# `this.m()` on a method the caller's class does not declare, but a base does.
INHERITED_THIS_FIXTURES = {
    "cpp": {
        "child.cpp": (
            "class CppBase {\n"
            "public:\n"
            "  void go() {}\n"
            "};\n"
            "class CppChild : public CppBase {\n"
            "public:\n"
            "  void run() { this->go(); }\n"
            "};\n"
        )
    },
    "java": {
        "Base.java": "public class Base {\n    protected void validate() {}\n}\n",
        "Child.java": (
            "public class Child extends Base {\n    public void run() { this.validate(); }\n}\n"
        ),
    },
    "kotlin": {
        "child.kt": (
            "open class KtBase {\n"
            "    open fun go() {}\n"
            "}\n"
            "class KtChild : KtBase() {\n"
            "    fun run() { this.go() }\n"
            "}\n"
        )
    },
    "csharp": {
        "child.cs": (
            "public class CsBase { public void Go() {} }\n"
            "public class CsChild : CsBase { public void Run() { this.Go(); } }\n"
        )
    },
    "dart": {
        "child.dart": (
            "class DartBase { void go() {} }\n"
            "class DartChild extends DartBase { void run() => this.go(); }\n"
        )
    },
}

# `this.m()` on a method neither the class nor a base declares, while an
# unrelated component in the repository has that name. No edge is correct.
EXTERNAL_BASE_FIXTURES = {
    "cpp": {
        "child.cpp": (
            "class Child : public ExternalBase {\n"
            "public:\n"
            "  void run() { this->validate(); }\n"
            "};\n"
            "class Other { public: void validate() {} };\n"
        )
    },
    "java": {
        "Child.java": (
            "public class Child extends com.other.Base {\n"
            "    public void run() { this.validate(); }\n"
            "}\n"
        ),
        "Other.java": "public class Other {\n    public void validate() {}\n}\n",
    },
    "kotlin": {
        "child.kt": (
            "class Child : ExternalBase() {\n"
            "    fun run() { this.validate() }\n"
            "}\n"
            "class Other {\n"
            "    fun validate() {}\n"
            "}\n"
        )
    },
    "csharp": {
        "child.cs": (
            "public class Child : External.Base { public void Run() { this.Validate(); } }\n"
            "public class Other { public void Validate() {} }\n"
        )
    },
    "dart": {
        "child.dart": (
            "class Child extends ExternalBase { void run() => this.validate(); }\n"
            "class Other { void validate() {} }\n"
        )
    },
}

# A C++ member defined out of line is attributed to a class id derived from the
# definition's qualified name, with no class component in that file. Its own
# members still resolve through `this`.
CPP_OUT_OF_LINE_FIXTURE = {
    "service.h": (
        "#include <string>\n"
        "class OrderService {\n"
        "public:\n"
        "  std::string place();\n"
        "  std::string placeBare();\n"
        "  std::string validate();\n"
        "};\n"
    ),
    "service.cpp": (
        '#include "service.h"\n\n'
        "std::string OrderService::place() { return this->validate(); }\n\n"
        "std::string OrderService::placeBare() { return validate(); }\n\n"
        'std::string OrderService::validate() { return "order ok"; }\n'
    ),
}

SUPER_FIXTURE = {
    "Base.java": (
        "package shop;\n\npublic class Base {\n    protected void validate(Object order) {}\n}\n"
    ),
    "Orders.java": (
        "package shop;\n\n"
        "public class Orders extends Base {\n"
        "    @Override\n"
        "    protected void validate(Object order) {\n"
        "        super.validate(order);\n"
        "        check(order);\n"
        "    }\n\n"
        "    void check(Object order) {}\n"
        "}\n"
    ),
    "Items.kt": (
        "package shop\n\n"
        "open class Items {\n"
        '    open fun describe(): String = "items"\n'
        "}\n\n"
        "class Carts : Items() {\n"
        '    override fun describe(): String = super.describe() + " cart"\n'
        "}\n"
    ),
}


def _call_graph(root: Path, files: dict[str, str], *, reverse: bool = False):
    """Build the call graph with the files in sorted or reversed order.

    Returns ``caller -> {callee}`` keyed by ``file:Class.method``, which reads
    the same in every language regardless of an id's scheme or discriminator.
    """
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    file_list = sorted(FileScanner().scan_directory(root), reverse=reverse)
    catalog = ComponentCatalog(None)
    analyzer = CodeAnalyzer(catalog)
    kb = analyzer.analyze_directory(root, "space", files=file_list)
    flow = FlowAnalyzer(catalog)
    flow.build_call_graph(kb.components, tree_cache=analyzer.take_parsed_trees())
    by_id = {component.id: component for component in kb.components}

    def name(component_id: str) -> str:
        component = by_id[component_id]
        parent_id = component.parent_component
        parent = by_id.get(parent_id) if parent_id else None
        if parent is not None:
            owner = f"{parent.get_simple_name()}."
        elif parent_id:
            # A C++ out-of-line member's owner is named by its id, with no class
            # component in the file to read the name from.
            owner = f"{parent_id.split('.')[-1]}."
        else:
            owner = ""
        return f"{component.file_path.name}:{owner}{component.get_simple_name()}"

    return {
        name(caller): {name(callee) for callee, _ in calls}
        for caller, calls in flow._call_graph.items()
        if calls
    }


@pytest.mark.parametrize("language", sorted(THIS_FIXTURES))
@pytest.mark.parametrize("reverse", [False, True], ids=["sorted", "reversed"])
def test_this_call_reaches_the_callers_own_method(tmp_path, language, reverse):
    fixture = THIS_FIXTURES[language]
    graph = _call_graph(tmp_path, fixture, reverse=reverse)

    (file_name,) = fixture
    if language == "csharp":
        place, place_bare, validate = "Place", "PlaceBare", "Validate"
    else:
        place, place_bare, validate = "place", "placeBare", "validate"
    assert graph.get(f"{file_name}:OrderService.{place}") == {
        f"{file_name}:OrderService.{validate}"
    }
    # The bare call keeps its edge, so both spellings resolve to the same method.
    assert graph.get(f"{file_name}:OrderService.{place_bare}") == {
        f"{file_name}:OrderService.{validate}"
    }


@pytest.mark.parametrize("language", sorted(INHERITED_THIS_FIXTURES))
@pytest.mark.parametrize("reverse", [False, True], ids=["sorted", "reversed"])
def test_this_call_reaches_an_inherited_method(tmp_path, language, reverse):
    graph = _call_graph(tmp_path, INHERITED_THIS_FIXTURES[language], reverse=reverse)

    expected = {
        "cpp": ("child.cpp:CppChild.run", "child.cpp:CppBase.go"),
        "java": ("Child.java:Child.run", "Base.java:Base.validate"),
        "kotlin": ("child.kt:KtChild.run", "child.kt:KtBase.go"),
        "csharp": ("child.cs:CsChild.Run", "child.cs:CsBase.Go"),
        "dart": ("child.dart:DartChild.run", "child.dart:DartBase.go"),
    }[language]
    assert expected[1] in graph.get(expected[0], set())


@pytest.mark.parametrize("reverse", [False, True], ids=["sorted", "reversed"])
def test_this_call_in_a_cpp_out_of_line_definition(tmp_path, reverse):
    graph = _call_graph(tmp_path, CPP_OUT_OF_LINE_FIXTURE, reverse=reverse)

    for caller in ("place", "placeBare"):
        assert graph.get(f"service.cpp:OrderService.{caller}") == {
            "service.cpp:OrderService.validate"
        }


@pytest.mark.parametrize("reverse", [False, True], ids=["sorted", "reversed"])
def test_super_call_reaches_the_base_method(tmp_path, reverse):
    graph = _call_graph(tmp_path, SUPER_FIXTURE, reverse=reverse)

    assert "Base.java:Base.validate" in graph.get("Orders.java:Orders.validate", set())
    assert "Items.kt:Items.describe" in graph.get("Items.kt:Carts.describe", set())


@pytest.mark.parametrize("language", sorted(EXTERNAL_BASE_FIXTURES))
@pytest.mark.parametrize("reverse", [False, True], ids=["sorted", "reversed"])
def test_a_base_the_repository_does_not_declare_yields_no_edge(tmp_path, language, reverse):
    graph = _call_graph(tmp_path, EXTERNAL_BASE_FIXTURES[language], reverse=reverse)

    callers = {
        "cpp": "child.cpp:Child.run",
        "java": "Child.java:Child.run",
        "kotlin": "child.kt:Child.run",
        "csharp": "child.cs:Child.Run",
        "dart": "child.dart:Child.run",
    }
    assert callers[language] not in graph
