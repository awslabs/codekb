"""Swallowed parser errors are logged at DEBUG and behave exactly as before."""

import logging
from pathlib import Path
from typing import Any

import pytest

from src.parsers import base_parser, go_parser
from src.parsers.go_parser import GoParser

FILE_PATH = Path("pkg/example.go")


class _BoomNode:
    """A syntax node whose child access, text and positions all raise."""

    def __init__(self, node_type: str = "weird_node") -> None:
        self.type = node_type

    @property
    def children(self) -> Any:
        raise RuntimeError("boom children")

    @property
    def text(self) -> Any:
        raise RuntimeError("boom text")

    @property
    def start_point(self) -> Any:
        raise RuntimeError("boom start_point")

    @property
    def end_point(self) -> Any:
        raise RuntimeError("boom end_point")

    @property
    def child_by_field_name(self) -> Any:
        raise RuntimeError("boom field")


class _BadText:
    """node.text whose decode fails."""

    def decode(self, *args: Any, **kwargs: Any) -> str:
        raise ValueError("cannot decode")


class _NodeWithBadText:
    type = "identifier"
    text = _BadText()
    start_point = (0, 0)
    end_point = (0, 3)


def _debug_records(caplog: pytest.LogCaptureFixture, module: Any) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == module.__name__]


@pytest.fixture
def go() -> GoParser:
    return GoParser()


def test_base_node_text_decode_failure_falls_back_to_source_lines(
    go: GoParser, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger=base_parser.__name__):
        result = go._get_node_text(_NodeWithBadText(), ["abc"])

    assert result == "abc"
    records = _debug_records(caplog, base_parser)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG
    assert "identifier" in records[0].getMessage()
    assert "cannot decode" in records[0].getMessage()


def test_base_node_text_without_source_lines_still_unknown(
    go: GoParser, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger=base_parser.__name__):
        assert go._get_node_text(_NodeWithBadText(), None) == "unknown"
    assert len(_debug_records(caplog, base_parser)) == 1


def test_base_node_text_out_of_range_lines_return_unknown(
    go: GoParser, caplog: pytest.LogCaptureFixture
) -> None:
    class _NoText:
        type = "identifier"
        text = None
        start_point = (5, 0)
        end_point = (5, 3)

    with caplog.at_level(logging.DEBUG, logger=base_parser.__name__):
        assert go._get_node_text(_NoText(), ["only one line"]) == "unknown"
    records = _debug_records(caplog, base_parser)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG


def test_base_node_text_simple_failure_returns_unknown(
    go: GoParser, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger=base_parser.__name__):
        assert go._get_node_text_simple(_NodeWithBadText()) == "unknown"
    records = _debug_records(caplog, base_parser)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG


def test_go_parameter_extraction_failure_returns_no_parameters(
    go: GoParser, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger=go_parser.__name__):
        result = go.extract_function_parameters(_BoomNode("function_declaration"), [])

    assert result == []
    records = _debug_records(caplog, go_parser)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG
    assert "function_declaration" in records[0].getMessage()
    assert "boom" in records[0].getMessage()


def test_go_receiver_type_failure_returns_none(
    go: GoParser, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG, logger=go_parser.__name__):
        assert go._extract_receiver_type(_BoomNode("parameter_list"), []) is None
    assert len(_debug_records(caplog, go_parser)) == 1


@pytest.mark.parametrize(
    "method",
    [
        "_extract_function_component",
        "_extract_method_component",
        "_extract_type_spec",
        "_extract_const_spec",
        "_extract_var_spec",
    ],
)
def test_go_component_extraction_failure_returns_none(
    go: GoParser, caplog: pytest.LogCaptureFixture, method: str
) -> None:
    with caplog.at_level(logging.DEBUG, logger=go_parser.__name__):
        result = getattr(go, method)(_BoomNode("some_decl"), [], FILE_PATH, None)

    assert result is None
    records = _debug_records(caplog, go_parser)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG
    assert "some_decl" in records[0].getMessage()
    assert str(FILE_PATH) in records[0].getMessage()


@pytest.mark.parametrize(
    "method",
    [
        "_extract_type_components",
        "_extract_const_components",
        "_extract_var_components",
    ],
)
def test_go_declaration_group_failure_returns_empty_list(
    go: GoParser, caplog: pytest.LogCaptureFixture, method: str
) -> None:
    with caplog.at_level(logging.DEBUG, logger=go_parser.__name__):
        result = getattr(go, method)(_BoomNode("some_group"), [], FILE_PATH, None)

    assert result == []
    records = _debug_records(caplog, go_parser)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG
    assert str(FILE_PATH) in records[0].getMessage()


def test_go_logs_nothing_above_debug_on_swallowed_errors(
    go: GoParser, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        go._extract_function_component(_BoomNode(), [], FILE_PATH, None)
        go.extract_function_parameters(_BoomNode(), [])
    assert [r for r in caplog.records if r.levelno > logging.DEBUG] == []
