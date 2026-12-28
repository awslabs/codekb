"""Python parameters: typed, default-with-type and splat parameters are recorded."""

from pathlib import Path

from src.core.tree_sitter_wrapper import TreeSitterWrapper

SAMPLE = """\
def top(a: int, b: str = "x", c=1, *args, **kw) -> int:
    return 1


class K:
    def m(self, x: "K", *, y: int = 2, z=3):
        return x
"""


def _parse(tmp_path: Path, source: str = SAMPLE):
    path = tmp_path / "m.py"
    path.write_text(source)
    result = TreeSitterWrapper().parse_file(path, "python")
    return {
        c.name.rsplit(".", 1)[-1]: c
        for c in result.components
        if c.type.value in ("function", "method")
    }


def _params(tmp_path: Path, source: str, name: str):
    component = _parse(tmp_path, source)[name]
    return [
        (p.name, p.type_hint, p.default_value, p.required) for p in component.attributes.parameters
    ]


def test_typed_parameter_has_type_hint(tmp_path):
    assert _params(tmp_path, "def f(a: int, b: list[str]):\n    pass\n", "f") == [
        ("a", "int", None, True),
        ("b", "list[str]", None, True),
    ]


def test_typed_default_parameter_has_type_and_default(tmp_path):
    assert _params(tmp_path, 'def f(b: str = "x", n: int = 3):\n    pass\n', "f") == [
        ("b", "str", '"x"', False),
        ("n", "int", "3", False),
    ]


def test_splat_parameters_keep_prefix_and_are_optional(tmp_path):
    assert _params(tmp_path, "def f(*args, **kw):\n    pass\n", "f") == [
        ("*args", None, None, False),
        ("**kw", None, None, False),
    ]


def test_annotated_splat_parameter(tmp_path):
    assert _params(tmp_path, "def f(*args: int, **kw: str):\n    pass\n", "f") == [
        ("*args", "int", None, False),
        ("**kw", "str", None, False),
    ]


def test_bare_star_and_slash_separators_are_not_parameters(tmp_path):
    names = [p[0] for p in _params(tmp_path, "def f(a: int, /, b, *, c: str):\n    pass\n", "f")]
    assert names == ["a", "b", "c"]


def test_keyword_only_and_positional_only_parameters(tmp_path):
    assert _params(tmp_path, "def f(a: int, /, b=1, *, c: str = 'k'):\n    pass\n", "f") == [
        ("a", "int", None, True),
        ("b", None, "1", False),
        ("c", "str", "'k'", False),
    ]


def test_method_self_is_kept(tmp_path):
    assert _params(tmp_path, SAMPLE, "m") == [
        ("self", None, None, True),
        ("x", '"K"', None, True),
        ("y", "int", "2", False),
        ("z", None, "3", False),
    ]


def test_untyped_and_default_parameters_unchanged(tmp_path):
    assert _params(tmp_path, "def f(a, b=2):\n    pass\n", "f") == [
        ("a", None, None, True),
        ("b", None, "2", False),
    ]


def test_component_ids_and_signatures_do_not_change(tmp_path):
    components = _parse(tmp_path)
    assert components["top"].attributes.signature == (
        'def top(a: int, b: str = "x", c=1, *args, **kw) -> int'
    )
    assert components["m"].attributes.signature == 'def m(self, x: "K", *, y: int = 2, z=3)'
    # Ids carry a path hash; the parameter list must not contribute to them.
    assert components["top"].id.endswith(".top")
    assert components["m"].id.endswith(".K.m")
    assert "(" not in components["top"].id and "(" not in components["m"].id
