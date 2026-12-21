"""The characterization helpers: normalising, golden files, fixture repositories and snapshots."""

import json
import subprocess
import zipfile

import pytest

from test import characterization
from test.characterization import (
    StatusRecorder,
    assert_matches_golden,
    build_fixture_repo,
    normalise,
    snapshot_bucket,
    zip_fixture_repo,
)


@pytest.fixture
def golden_root(tmp_path, monkeypatch):
    root = tmp_path / "goldens"
    monkeypatch.setattr(characterization, "GOLDEN_ROOT", root)
    return root


def test_normalise_replaces_times_uuids_shas_and_tmp_paths(tmp_path):
    observed = normalise(
        {
            "updated_at": "2026-12-20T10:00:00Z",
            "elapsed_seconds": 12.5,
            "note": "started 2026-12-20T10:00:00.123+00:00",
            "run": "3f2b8c1e-5d4a-4b6f-9a7c-1e2d3c4b5a69",
            "commit": "a" * 40,
            "etag": '"' + "b" * 32 + '"',
            "path": f"{tmp_path}/clone/src/main.py",
            "scratch": "/tmp/codekb/space-1",
            "ratio": 0.123456789,
            "count": 3,
            "ready": True,
        },
        tmp_root=tmp_path,
    )

    assert observed == {
        "updated_at": "<time>",
        "elapsed_seconds": "<time>",
        "note": "started <time>",
        "run": "<uuid>",
        "commit": "<sha>",
        "etag": "<etag>",
        "path": "<tmp>/clone/src/main.py",
        "scratch": "<tmp>/space-1",
        "ratio": 0.123457,
        "count": 3,
        "ready": True,
    }


def test_normalise_sorts_lists_of_identified_dicts_but_keeps_status_transition_order():
    components = [{"id": "b", "n": 1}, {"id": "a", "n": 2}]
    transitions = [
        {"status": "ANALYZING", "step": "clone", "step_status": "done"},
        {"status": "ANALYZING", "step": "analyze", "step_status": "done"},
        {"status": "READY", "step": "finalize", "step_status": "done"},
    ]

    observed = normalise({"components": components, "status_transitions": transitions})

    assert [item["id"] for item in observed["components"]] == ["a", "b"]
    assert observed["status_transitions"] == transitions


def test_assert_matches_golden_fails_with_diff_on_mismatch(golden_root):
    (golden_root / "demo").mkdir(parents=True)
    (golden_root / "demo" / "case.json").write_text('{\n  "value": 1\n}\n', encoding="utf-8")

    assert_matches_golden("demo", "case", {"value": 1})
    with pytest.raises(AssertionError) as failure:
        assert_matches_golden("demo", "case", {"value": 2})

    message = str(failure.value)
    assert "demo/case no longer matches its golden" in message
    assert '-  "value": 1' in message
    assert '+  "value": 2' in message


def test_assert_matches_golden_refuses_to_overwrite_existing_golden(golden_root, monkeypatch):
    monkeypatch.setenv("CODEKB_UPDATE_GOLDEN", "1")
    (golden_root / "demo").mkdir(parents=True)
    golden = golden_root / "demo" / "case.json"
    golden.write_text('{\n  "value": 1\n}\n', encoding="utf-8")

    with pytest.raises(AssertionError):
        assert_matches_golden("demo", "case", {"value": 2})

    assert json.loads(golden.read_text(encoding="utf-8")) == {"value": 1}


def test_assert_matches_golden_writes_an_absent_golden_only_when_asked(golden_root, monkeypatch):
    monkeypatch.delenv("CODEKB_UPDATE_GOLDEN", raising=False)
    with pytest.raises(AssertionError, match="No golden at"):
        assert_matches_golden("demo", "new", {"value": 1})
    assert not (golden_root / "demo" / "new.json").exists()

    monkeypatch.setenv("CODEKB_UPDATE_GOLDEN", "1")
    assert_matches_golden("demo", "new", {"value": 1})

    assert (golden_root / "demo" / "new.json").read_text(encoding="utf-8") == '{\n  "value": 1\n}\n'


def test_build_fixture_repo_creates_a_committed_git_repository(tmp_path):
    repo = build_fixture_repo(tmp_path / "repo", ["parser_test_python.py"])

    assert (repo / "src" / "parser_test_python.py").is_file()
    commits = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    )
    assert commits.stdout.strip() == "1"


def test_zip_fixture_repo_leaves_out_the_git_directory(tmp_path):
    repo = build_fixture_repo(tmp_path / "repo", ["parser_test_python.py"])

    archive = zip_fixture_repo(repo, tmp_path / "source.zip")

    with zipfile.ZipFile(archive) as opened:
        assert opened.namelist() == ["src/parser_test_python.py"]


def test_snapshot_bucket_reads_moto_objects(mock_s3):
    mock_s3.put_object(
        Bucket="codekb-knowledgebase", Key="characterization/a.json", Body=b'{"x": 1}'
    )
    mock_s3.put_object(
        Bucket="codekb-knowledgebase", Key="characterization/b.bin", Body=b"\xff\x00"
    )

    observed = snapshot_bucket(mock_s3, "codekb-knowledgebase", "characterization/")

    assert observed["characterization/a.json"] == {"x": 1}
    assert observed["characterization/b.bin"]["bytes"] == 2
    assert len(observed["characterization/b.bin"]["sha256"]) == 64


def test_status_recorder_records_calls_in_order_and_forwards_to_the_original():
    forwarded = []

    def original(service, space_id, status, step, step_status, extra=None, refresh_run=False):
        forwarded.append((service, space_id, status))

    recorder = StatusRecorder()
    recording = recorder.wrap(original)

    recording("service", "space", "ANALYZING", "clone", "done")
    recording("service", "space", "READY", "finalize", "done", extra={"k": 1})

    assert recorder.transitions == [
        {"status": "ANALYZING", "step": "clone", "step_status": "done"},
        {"status": "READY", "step": "finalize", "step_status": "done"},
    ]
    assert forwarded == [("service", "space", "ANALYZING"), ("service", "space", "READY")]
