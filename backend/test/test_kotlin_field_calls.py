"""End-to-end: a Kotlin class-property receiver (``repo.count()`` /
``this.repo.count()``) resolves to the property's type, so the caller gains a
real call-graph edge. Mirrors the Java/TypeScript/Dart field-receiver behaviour.

Component ids are built by the real parser, so each test runs under both id
schemes (V1 stem ids, V2 path ids)."""

import tempfile
from pathlib import Path
from typing import Dict, Set, Tuple

import pytest

from src.analysis.code_analyzer import CodeAnalyzer
from src.catalog.component_catalog import ComponentCatalog
from src.core.models import IdScheme
from src.flow.flow_analyzer import FlowAnalyzer

pytest.importorskip("tree_sitter_kotlin")

_REPO = "class Repo {\n    fun count(): Int = 0\n}\n"
_OTHER = "class Other {\n    fun count(): Int = 1\n}\n"


@pytest.fixture(params=[IdScheme.V1_STEM, IdScheme.V2_PATH], ids=["v1", "v2"])
def scheme(request):
    return request.param


def _edges(files: Dict[str, str], scheme: IdScheme) -> Tuple[Set[Tuple[str, str]], list]:
    """Analyze files; return ``{("Class.method", "Class.method")}`` edges and components."""
    root = Path(tempfile.mkdtemp())
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    catalog = ComponentCatalog()
    kb = CodeAnalyzer(catalog).analyze_directory(root, space_id="t", id_scheme=scheme)
    graph = FlowAnalyzer(catalog).build_call_graph(kb.components)

    by_id = {c.id: c for c in kb.components}

    def label(component_id: str) -> str:
        comp = by_id[component_id]
        if not comp.parent_component:
            return comp.get_simple_name()
        return f"{comp.parent_component.rsplit('.', 1)[-1]}.{comp.get_simple_name()}"

    edges = {(label(a), label(b)) for a, calls in graph.items() for b in calls}
    return edges, kb.components


def test_primary_constructor_property_bare_and_this(scheme):
    src = _REPO + (
        "class A(private val repo: Repo) {\n"
        "    fun viaBare(): Int = repo.count()\n"
        "    fun viaThis(): Int = this.repo.count()\n"
        "}\n"
    )
    edges, _ = _edges({"a.kt": src}, scheme)
    assert ("A.viaBare", "Repo.count") in edges
    assert ("A.viaThis", "Repo.count") in edges


def test_body_property_annotated_constructed_and_lateinit(scheme):
    src = (
        _REPO
        + _OTHER
        + (
            "class B {\n"
            "    private val repo: Repo = Repo()\n"
            "    val made = Other()\n"
            "    lateinit var late: Other\n"
            "    fun a(): Int = repo.count()\n"
            "    fun b(): Int = made.count()\n"
            "    fun c(): Int = late.count()\n"
            "}\n"
        )
    )
    edges, _ = _edges({"b.kt": src}, scheme)
    assert {("B.a", "Repo.count"), ("B.b", "Other.count"), ("B.c", "Other.count")} <= edges


def test_safe_call_on_nullable_property(scheme):
    src = _REPO + "class C(val opt: Repo?) {\n    fun f(): Int? = opt?.count()\n}\n"
    edges, _ = _edges({"c.kt": src}, scheme)
    assert ("C.f", "Repo.count") in edges


def test_not_null_assertion_on_property_and_local(scheme):
    src = _REPO + (
        "class C(val opt: Repo?) {\n"
        "    fun f(): Int = opt!!.count()\n"
        "    fun g(r: Repo): Int = r!!.count()\n"
        "}\n"
    )
    edges, _ = _edges({"c.kt": src}, scheme)
    assert ("C.f", "Repo.count") in edges
    assert ("C.g", "Repo.count") in edges


def test_plain_constructor_parameter_gets_no_edge(scheme):
    src = _REPO + "class D(repo: Repo) {\n    fun f(): Int = repo.count()\n}\n"
    edges, _ = _edges({"d.kt": src}, scheme)
    assert not any(caller == "D.f" for caller, _ in edges)


def test_generic_qualified_and_primitive_properties_get_no_edge(scheme):
    src = _REPO + (
        "class G(val items: List<Repo>, val q: a.b.Repo, val n: Int) {\n"
        "    fun f(): Int = items.count()\n"
        "    fun g(): Int = q.count()\n"
        "    fun h(): Int = n.count()\n"
        "}\n"
    )
    edges, _ = _edges({"g.kt": src}, scheme)
    assert not any(caller.startswith("G.") for caller, _ in edges)


def test_ambiguous_type_in_two_other_files_gets_no_edge(scheme):
    files = {
        "a/RepoA.kt": "package a\n" + _REPO,
        "b/RepoB.kt": "package b\n" + _REPO,
        "Svc.kt": "class Svc(private val repo: Repo) {\n    fun go(): Int = repo.count()\n}\n",
    }
    edges, _ = _edges(files, scheme)
    assert not any(caller == "Svc.go" for caller, _ in edges)


def test_same_file_type_wins_over_other_file_type(scheme):
    files = {
        "other/RepoOther.kt": (
            "package other\nclass Repo {\n    fun count(): Int = 9\n    fun extra(): Int = 1\n}\n"
        ),
        "Svc.kt": _REPO
        + (
            "class Svc(private val repo: Repo) {\n"
            "    fun go(): Int = repo.count()\n"
            "    fun other(): Int = repo.extra()\n"
            "}\n"
        ),
    }
    edges, _ = _edges(files, scheme)
    assert ("Svc.go", "Repo.count") in edges
    # `extra` exists only on the other file's Repo: the same-file Repo is
    # the sole candidate, so it is not reachable.
    assert ("Svc.other", "Repo.extra") not in edges


def test_two_classes_same_property_name_resolve_to_own_type(scheme):
    src = (
        _REPO
        + _OTHER
        + (
            "class X(val r: Repo) {\n    fun f(): Int = r.count()\n}\n"
            "class Y(val r: Other) {\n    fun f(): Int = r.count()\n}\n"
        )
    )
    edges, _ = _edges({"xy.kt": src}, scheme)
    assert ("X.f", "Repo.count") in edges
    assert ("Y.f", "Other.count") in edges
    assert ("X.f", "Other.count") not in edges
    assert ("Y.f", "Repo.count") not in edges


def test_nested_class_property_applies_only_to_inner_methods(scheme):
    src = _REPO + (
        "class Outer {\n"
        "    class Inner {\n"
        "        val r: Repo = Repo()\n"
        "        fun inner(): Int = r.count()\n"
        "    }\n"
        "    fun outer(r: Int): Int = 0\n"
        "}\n"
    )
    edges, _ = _edges({"n.kt": src}, scheme)
    assert ("Inner.inner", "Repo.count") in edges
    assert not any(caller == "Outer.outer" for caller, _ in edges)


def test_typed_local_shadows_property(scheme):
    src = (
        _REPO
        + _OTHER
        + (
            "class S(private val repo: Repo) {\n"
            "    fun f(): Int {\n"
            "        val repo: Other = Other()\n"
            "        return repo.count()\n"
            "    }\n"
            "}\n"
        )
    )
    edges, _ = _edges({"s.kt": src}, scheme)
    assert ("S.f", "Other.count") in edges
    assert ("S.f", "Repo.count") not in edges


def test_invoke_call_on_property_has_no_edge_to_the_property(scheme):
    src = (
        "class UseCase {\n    operator fun invoke(x: Int): Int = x\n}\n"
        "class Ctl(private val useCase: UseCase) {\n"
        "    fun f(): Int = useCase(1)\n"
        "}\n"
    )
    edges, comps = _edges({"u.kt": src}, scheme)
    # Known limit (separate issue): no edge, and in particular none onto the
    # property component itself.
    assert not any(caller == "Ctl.f" for caller, _ in edges)


def test_index_is_unchanged_by_constructor_properties(scheme):
    src = _REPO + "class A(private val repo: Repo) {\n    fun f(): Int = repo.count()\n}\n"
    _, comps = _edges({"a.kt": src}, scheme)
    assert sorted(c.get_simple_name() for c in comps) == sorted(["Repo", "count", "A", "f"])


def test_java_class_with_same_name_is_not_a_target(scheme):
    files = {
        "Repo.java": "class Repo {\n    int count() { return 0; }\n}\n",
        "Svc.kt": "class Svc(private val repo: Repo) {\n    fun go(): Int = repo.count()\n}\n",
    }
    edges, _ = _edges(files, scheme)
    assert not any(caller == "Svc.go" for caller, _ in edges)


def test_property_chain_across_layers(scheme):
    files = {
        "Client.kt": "class Client {\n    fun post(): Int = 1\n}\n",
        "Gateway.kt": "class Gateway(private val client: Client) {\n    fun agg(): Int = client.post()\n}\n",
        "Repo.kt": "class RepoImpl(private val gateway: Gateway) {\n    fun fetch(): Int = gateway.agg()\n}\n",
        "Ctl.kt": "class Ctl(private val repo: RepoImpl) {\n    fun get(): Int = this.repo.fetch()\n}\n",
    }
    edges, _ = _edges(files, scheme)
    assert {
        ("Ctl.get", "RepoImpl.fetch"),
        ("RepoImpl.fetch", "Gateway.agg"),
        ("Gateway.agg", "Client.post"),
    } <= edges
