"""One over-long expression must not remove the whole file from the index."""

from pathlib import Path

import pytest

from src.core.config import get_positive_int
from src.core.tree_sitter_wrapper import TreeSitterWrapper
from src.parsers.parser_factory import ParserFactory  # noqa: F401  registers the parsers


def _parse(tmp_path: Path, name: str, source: str, language: str):
    path = tmp_path / name
    path.write_text(source)
    return TreeSitterWrapper().parse_file(path, language)


def _names(result) -> list[str]:
    return [c.name.split(".", 1)[-1] for c in result.components]


def _chain(terms: int) -> str:
    return " + ".join(["a"] * terms)


def test_long_js_expression_keeps_rest_of_file(tmp_path):
    source = "function ok() { return 1; }\nconst x = " + _chain(700) + ";\n"
    result = _parse(tmp_path, "n.js", source, "javascript")

    assert _names(result) == ["ok", "x"]
    assert len(result.parse_errors) == 1
    assert "line 2" in result.parse_errors[0]
    assert "maximum depth" in result.parse_errors[0]
    x = next(c for c in result.components if c.name.endswith("x"))
    assert (x.line_number, x.end_line_number) == (2, 2)


def test_shallow_expression_is_untouched(tmp_path):
    source = "function ok() { return 1; }\nconst x = " + _chain(100) + ";\n"
    result = _parse(tmp_path, "n.js", source, "javascript")

    assert _names(result) == ["ok", "x"]
    assert result.parse_errors == []


def test_long_python_expression_keeps_rest_of_file(tmp_path):
    source = "def ok():\n    return 1\n\n\nx = " + _chain(700) + "\n\n\ndef after():\n    pass\n"
    result = _parse(tmp_path, "n.py", source, "python")

    assert {"ok", "x", "after"} <= set(_names(result))
    assert len(result.parse_errors) == 1
    assert "line 5" in result.parse_errors[0]


def test_long_typescript_expression_keeps_rest_of_file(tmp_path):
    source = "export function ok(): number { return 1; }\nconst x = " + _chain(700) + ";\n"
    result = _parse(tmp_path, "n.ts", source, "typescript")

    assert {"ok", "x"} <= set(_names(result))
    assert len(result.parse_errors) == 1


@pytest.mark.parametrize(
    ("language", "name", "source"),
    [
        (
            "javascript",
            "d.js",
            "function ok() { return 1; }\n" + "function f() {" * 800 + "}" * 800 + "\n",
        ),
        (
            "python",
            "d.py",
            "def ok():\n    return 1\n\n"
            + "".join(f"{' ' * i}if True:\n" for i in range(600))
            + " " * 600
            + "pass\n",
        ),
    ],
)
def test_genuinely_deep_declarations_are_still_refused(tmp_path, language, name, source):
    limit = get_positive_int("analysis.max_ast_depth")
    assert limit < 800

    result = _parse(tmp_path, name, source, language)

    assert result.components == []
    assert any("Syntax tree exceeds maximum depth" in e for e in result.parse_errors)
