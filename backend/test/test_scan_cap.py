"""Tests for the reporting of ``analysis.max_files_per_directory`` truncation.

Each test drives a real ``FileScanner`` against a ``tmp_path`` tree. No path in
these trees sits under a directory the exclude list prunes.
"""

import logging
from pathlib import Path
from typing import Any, Dict

import pytest

from src.core import file_utils
from src.core.file_utils import FileScanner

_SUPPORTED = {
    "python": {"extensions": [".py"], "parser": "tree-sitter-python"},
    "dart": {
        "extensions": [".dart"],
        "parser": "tree-sitter-dart",
        "generated_file_patterns": ["*.g.dart"],
    },
}


def _scanner(monkeypatch: pytest.MonkeyPatch, limit: int) -> FileScanner:
    values: Dict[str, Any] = {
        "analysis.exclude_patterns": [".git", "node_modules"],
        "analysis.supported_languages": _SUPPORTED,
        "analysis.unsupported_languages": {"swift": {"extensions": [".swift"]}},
        "analysis.max_file_size_mb": 10,
        "analysis.max_files_per_directory": limit,
    }
    monkeypatch.setattr(
        file_utils, "get_config", lambda key, default=None: values.get(key, default)
    )
    monkeypatch.setattr(file_utils, "require_config", lambda key: values[key])
    return FileScanner()


def _make_files(root: Path, count: int, prefix: str = "m") -> None:
    for i in range(count):
        (root / f"{prefix}{i:02d}.py").write_text("x = 1\n", encoding="utf-8")


def test_scan_under_the_cap_is_not_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_files(tmp_path, 3)
    scanner = _scanner(monkeypatch, 5)

    files = scanner.scan_directory(tmp_path)

    assert len(files) == 3
    assert scanner.scan_summary is not None
    assert scanner.scan_summary.analyzed == scanner.scan_summary.discovered == 3
    assert scanner.scan_summary.truncated is False


def test_scan_over_the_cap_reports_how_many_were_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_files(tmp_path, 12)
    scanner = _scanner(monkeypatch, 5)

    files = scanner.scan_directory(tmp_path)

    assert len(files) == 5
    summary = scanner.scan_summary
    assert summary is not None
    assert (summary.limit, summary.analyzed, summary.discovered) == (5, 5, 12)
    assert summary.truncated is True
    assert summary.to_dict() == {
        "limit": 5,
        "analyzed": 5,
        "discovered": 12,
        "truncated": True,
    }


def test_scan_at_exactly_the_cap_is_not_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_files(tmp_path, 5)
    scanner = _scanner(monkeypatch, 5)

    scanner.scan_directory(tmp_path)

    assert scanner.scan_summary is not None
    assert scanner.scan_summary.discovered == 5
    assert scanner.scan_summary.truncated is False


def test_truncation_is_logged_with_both_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _make_files(tmp_path, 12)
    scanner = _scanner(monkeypatch, 5)

    with caplog.at_level(logging.WARNING):
        scanner.scan_directory(tmp_path)

    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("5 of 12" in m and "analysis.max_files_per_directory" in m for m in messages)


def test_no_truncation_warning_under_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _make_files(tmp_path, 3)
    scanner = _scanner(monkeypatch, 5)

    with caplog.at_level(logging.WARNING):
        scanner.scan_directory(tmp_path)

    assert not [r for r in caplog.records if "source files:" in r.getMessage()]


def test_files_kept_are_the_first_in_walk_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_files(tmp_path, 12)
    (tmp_path / "sub").mkdir()
    _make_files(tmp_path / "sub", 4, prefix="s")

    uncapped = _scanner(monkeypatch, 10000).scan_directory(tmp_path)
    capped = _scanner(monkeypatch, 5).scan_directory(tmp_path)

    assert capped == uncapped[:5]


def test_a_second_scan_resets_the_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    big = tmp_path / "big"
    small = tmp_path / "small"
    big.mkdir()
    small.mkdir()
    _make_files(big, 12)
    _make_files(small, 2)
    scanner = _scanner(monkeypatch, 5)

    scanner.scan_directory(big)
    scanner.scan_directory(small)

    assert scanner.scan_summary is not None
    assert scanner.scan_summary.discovered == 2
    assert scanner.scan_summary.truncated is False


def test_generated_and_unsupported_files_do_not_count_toward_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_files(tmp_path, 10)
    (tmp_path / "model.g.dart").write_text("// generated\n", encoding="utf-8")
    (tmp_path / "app.swift").write_text("// swift\n", encoding="utf-8")
    scanner = _scanner(monkeypatch, 5)

    scanner.scan_directory(tmp_path)

    assert scanner.generated_files == {"dart": 1}
    assert scanner.skipped_files == {"swift": 1}
    assert scanner.scan_summary is not None
    assert scanner.scan_summary.discovered == 10
