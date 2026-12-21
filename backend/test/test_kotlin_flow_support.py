"""Unit tests for extract_kotlin_field_types: which class properties are typed,
and which declarations are deliberately not reported."""

import pytest
from tree_sitter import Language, Parser

try:  # pragma: no cover - import guard, mirrors the other language modules
    import tree_sitter_kotlin as tsk

    KOTLIN_AVAILABLE = True
except ImportError:  # pragma: no cover
    tsk = None
    KOTLIN_AVAILABLE = False

from src.flow.kotlin_flow_support import extract_kotlin_field_types

pytestmark = pytest.mark.skipif(not KOTLIN_AVAILABLE, reason="tree_sitter_kotlin not installed")


def _fields(source: str):
    src = source.encode()
    tree = Parser(Language(tsk.language())).parse(src)

    def get_text(node):
        return src[node.start_byte : node.end_byte].decode("utf-8")

    return extract_kotlin_field_types(tree.root_node, get_text)


def test_primary_constructor_val_and_var_are_properties():
    assert _fields("class A(private val repo: Repo, var other: Other)\n") == [
        ("A", "repo", "Repo"),
        ("A", "other", "Other"),
    ]


def test_plain_constructor_parameter_is_not_a_property():
    assert _fields("class D(repo: Repo)\n") == []


def test_body_property_annotated_or_constructed():
    src = (
        "class B {\n"
        "    private val repo: Repo = Repo()\n"
        "    val made = Maker()\n"
        "    lateinit var other: Other\n"
        "}\n"
    )
    assert _fields(src) == [("B", "repo", "Repo"), ("B", "made", "Maker"), ("B", "other", "Other")]


def test_nullable_type_is_unwrapped():
    assert _fields("class C(val opt: Repo?)\n") == [("C", "opt", "Repo")]


def test_generic_qualified_and_untyped_are_skipped():
    src = (
        "class G(val items: List<Repo>, val q: a.b.Repo) {\n"
        "    val n: Int = 1\n"
        "    val lazyRepo by lazy { Repo() }\n"
        "    val x = 5\n"
        "}\n"
    )
    assert [f for f in _fields(src) if f[2] != "Int"] == []


def test_each_class_owns_its_own_properties_including_nested_and_objects():
    src = (
        "class Outer(val a: A) {\n"
        "    val b: B = B()\n"
        "    class Inner {\n"
        "        val c: C = C()\n"
        "    }\n"
        "}\n"
        "object Obj {\n"
        "    val d: D = D()\n"
        "}\n"
    )
    assert sorted(_fields(src)) == [
        ("Inner", "c", "C"),
        ("Obj", "d", "D"),
        ("Outer", "a", "A"),
        ("Outer", "b", "B"),
    ]


def test_same_property_name_in_two_classes_is_kept_per_class():
    src = "class X(val r: Repo)\nclass Y(val r: Other)\n"
    assert _fields(src) == [("X", "r", "Repo"), ("Y", "r", "Other")]


def test_duplicate_class_property_pair_is_reported_once():
    src = "class X(val r: Repo) {\n    val r: Repo = Repo()\n}\n"
    assert _fields(src) == [("X", "r", "Repo")]
