"""Go function-local `var` declarations are not components; package-level ones are."""

import tempfile
from pathlib import Path
from typing import List, Tuple

from src.core.models import ComponentType
from src.core.tree_sitter_wrapper import TreeSitterWrapper
from src.parsers.parser_factory import ParserFactory  # noqa: F401  registers the parsers


def _parse(source: str) -> List[Tuple[ComponentType, str]]:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "b.go"
        path.write_text(source)
        result = TreeSitterWrapper().parse_file(path, "go")
    return [(c.type, c.name.split(".", 1)[-1]) for c in result.components]


def _variables(source: str) -> List[str]:
    return sorted(n for t, n in _parse(source) if t == ComponentType.VARIABLE)


def test_local_var_is_not_a_component():
    src = "package main\n\nfunc main() {\n\tvar s int\n\t_ = s\n}\n"
    assert _variables(src) == []


def test_package_level_var_is_a_component():
    src = "package main\n\nvar Count int\n\nfunc main() {}\n"
    assert _variables(src) == ["Count"]


def test_var_block_inside_function_is_not_a_component():
    src = "package main\n\nfunc main() {\n\tvar (\n\t\ta int\n\t\tb string\n\t)\n\t_, _ = a, b\n}\n"
    assert _variables(src) == []


def test_closure_in_package_var_keeps_var_but_not_its_locals():
    src = "package main\n\nvar handler = func() {\n\tvar inner int\n\t_ = inner\n}\n"
    assert _variables(src) == ["handler"]


def test_local_var_in_function_literal_is_not_a_component():
    src = (
        "package main\n\nfunc main() {\n\tf := func() {\n\t\tvar x int\n\t\t_ = x\n\t}\n\tf()\n}\n"
    )
    assert _variables(src) == []


def test_local_var_in_method_is_not_a_component():
    src = "package main\n\ntype S struct{}\n\nfunc (s S) Run() {\n\tvar buf []byte\n\t_ = buf\n}\n"
    assert _variables(src) == []


def test_functions_methods_and_types_are_unchanged():
    src = (
        "package main\n\n"
        "type S struct{}\n\n"
        "var Global int\n\n"
        "func (s S) Run() {\n\tvar a int\n\t_ = a\n}\n\n"
        "func main() {\n\tvar s S\n\ts.Run()\n}\n"
    )
    got = _parse(src)
    assert [n for t, n in got if t == ComponentType.METHOD] == ["S.Run"]
    assert [n for t, n in got if t == ComponentType.FUNCTION] == ["main"]
    assert [n for t, n in got if t != ComponentType.VARIABLE and n == "S"]
    assert _variables(src) == ["Global"]
    assert len(got) == 4
