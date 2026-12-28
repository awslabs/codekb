"""Tests for the entry-count limit on uploaded zips (``storage.s3.max_zip_entries``)."""

import zipfile

import pytest

from src.core.config import get_config
from src.service.codekb_service import safe_extract_zip

_LIMIT = 10 * 1024 * 1024


def _make_zip(path, count):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
        for i in range(count):
            zf.writestr(f"d/f{i}.py", b"")
    return path


def test_archive_over_the_cap_is_rejected_before_extraction(tmp_path):
    src = _make_zip(tmp_path / "many.zip", 6)
    dest = tmp_path / "out"
    with zipfile.ZipFile(src) as zf, pytest.raises(ValueError):
        safe_extract_zip(zf, dest, _LIMIT, max_entries=5)
    assert not dest.exists() or not any(dest.iterdir())


def test_archive_at_the_cap_is_accepted(tmp_path):
    src = _make_zip(tmp_path / "ok.zip", 5)
    dest = tmp_path / "out"
    with zipfile.ZipFile(src) as zf:
        safe_extract_zip(zf, dest, _LIMIT, max_entries=5)
    assert len(list((dest / "d").iterdir())) == 5


def test_error_message_names_count_and_limit(tmp_path):
    src = _make_zip(tmp_path / "many.zip", 6)
    with zipfile.ZipFile(src) as zf, pytest.raises(ValueError) as exc:
        safe_extract_zip(zf, tmp_path / "out", _LIMIT, max_entries=5)
    assert str(exc.value) == "zip has 6 entries, exceeding the 5-entry limit"


@pytest.mark.parametrize("cap", [0, -1])
def test_non_positive_cap_disables_the_check(tmp_path, cap):
    src = _make_zip(tmp_path / "many.zip", 6)
    dest = tmp_path / "out"
    with zipfile.ZipFile(src) as zf:
        safe_extract_zip(zf, dest, _LIMIT, max_entries=cap)
    assert len(list((dest / "d").iterdir())) == 6


def test_default_cap_is_configured():
    cap = get_config("storage.s3.max_zip_entries")
    assert isinstance(cap, int) and cap > 0


def test_existing_callers_without_the_keyword_are_unchanged(tmp_path):
    src = _make_zip(tmp_path / "many.zip", 6)
    dest = tmp_path / "out"
    with zipfile.ZipFile(src) as zf:
        safe_extract_zip(zf, dest, _LIMIT)
    assert len(list((dest / "d").iterdir())) == 6
