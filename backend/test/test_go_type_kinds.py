"""Go type declarations are classified by their type: struct, interface or other."""

from pathlib import Path

from src.core.models import ComponentType
from src.core.tree_sitter_wrapper import TreeSitterWrapper

FIXTURE = Path(__file__).parent / "fixtures" / "parser_test_go.go"

SOURCE = """package main

type S struct{}

type I interface{ M() }

type A int

type (
    G struct{ x int }
    F func(int) int
)
"""


def _short(name):
    # Component names carry a path hash prefix (`file<hash>.Name`); keep the bare name.
    return name.rsplit(".", 1)[-1]


def _kinds(tmp_path, source=SOURCE):
    path = tmp_path / "b.go"
    path.write_text(source)
    result = TreeSitterWrapper().parse_file(path, "go")
    return {_short(c.name): c for c in result.components}


def test_struct_is_class(tmp_path):
    assert _kinds(tmp_path)["S"].type == ComponentType.CLASS


def test_interface_is_interface(tmp_path):
    assert _kinds(tmp_path)["I"].type == ComponentType.INTERFACE


def test_grouped_declaration_kinds(tmp_path):
    comps = _kinds(tmp_path)
    assert comps["G"].type == ComponentType.CLASS
    assert comps["F"].type == ComponentType.CONSTANT


def test_defined_and_func_types_stay_constant(tmp_path):
    comps = _kinds(tmp_path)
    assert comps["A"].type == ComponentType.CONSTANT
    assert comps["F"].type == ComponentType.CONSTANT


def test_ids_and_visibility_unchanged_by_kind(tmp_path):
    comps = _kinds(
        tmp_path,
        "package main\n\ntype pub struct{}\ntype Pub interface{}\n",
    )
    assert comps["pub"].attributes.visibility.value == "private"
    assert comps["Pub"].attributes.visibility.value == "public"
    # Ids must not depend on the kind: the same names as constants give the same ids.
    again = _kinds(tmp_path, "package main\n\ntype pub int\ntype Pub int\n")
    assert comps["pub"].id == again["pub"].id
    assert comps["Pub"].id == again["Pub"].id


def test_fixture_file_has_classes_and_interfaces():
    result = TreeSitterWrapper().parse_file(FIXTURE, "go")
    by_name = {_short(c.name): c.type for c in result.components}
    assert by_name["User"] == ComponentType.CLASS
    assert by_name["Repository"] == ComponentType.INTERFACE
    assert by_name["UserID"] == ComponentType.CONSTANT
    assert by_name["HandlerFunc"] == ComponentType.CONSTANT
