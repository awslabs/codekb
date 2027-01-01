"""A new space whose worker stops before its first heartbeat must still end FAILED.

``start_analysis`` and ``start_upload_analysis`` write the first ANALYZING
status with ``started_at`` but no ``updated_at``. The worker adds ``updated_at``
on its first step. If it stops before that, the stale check in
``get_analysis_status`` has no age to compare, so the space stayed ANALYZING
forever and ``mark_space_deleting`` refused it (HTTP 409).
"""

import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from src.service.codekb_service import CodeKBService
from src.service.errors import SpaceBusyError
from src.service.source_provider import SourceCodeProvider


def _seed(svc: CodeKBService, space_id: str, **fields) -> None:
    doc = {"space_id": space_id, "status": "ANALYZING", "source_type": "upload", **fields}
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(),
        Key=f"spaces/{space_id}/status.json",
        Body=json.dumps(doc).encode("utf-8"),
        ContentType="application/json",
    )


def _ago(**delta) -> str:
    return (datetime.now(timezone.utc) - timedelta(**delta)).isoformat()


@pytest.fixture
def svc():
    return CodeKBService.instance()


def test_stale_start_without_heartbeat_fails_and_can_be_deleted(svc):
    # 13 h is past summarization.fail_after_stale_s (12 h by default).
    _seed(svc, "nh1", started_at=_ago(hours=13))

    status = svc.get_analysis_status("nh1")

    assert status["status"] == "FAILED"
    assert "made no progress" in status["error"]
    svc.mark_space_deleting("nh1")
    assert svc._read_status("nh1")["status"] == "DELETING"


def test_recent_start_without_heartbeat_stays_analyzing(svc):
    _seed(svc, "nh2", started_at=_ago(minutes=1))

    assert svc.get_analysis_status("nh2")["status"] == "ANALYZING"


def test_worker_that_cannot_create_its_working_tree_fails_the_space(svc, tmp_path, monkeypatch):
    # A cache root that is a file: creating the working tree under it raises
    # OSError, as a full disk or a read-only mount would.
    not_a_dir = tmp_path / "cache-root"
    not_a_dir.write_text("")
    provider = SourceCodeProvider(svc.kb_manager, cache_root=not_a_dir, max_size_gb=0)
    monkeypatch.setattr(svc, "source_provider", provider)

    up = svc.generate_upload_url("nh3")
    sid = up["space_id"]
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(), Key=up["s3_key"], Body=b"PK\x05\x06" + b"\0" * 18
    )
    svc.start_upload_analysis(sid, "nh3")

    deadline = time.monotonic() + 5.0
    while svc._read_status(sid)["status"] == "ANALYZING" and time.monotonic() < deadline:
        time.sleep(0.05)

    status = svc._read_status(sid)
    assert status["status"] == "FAILED"
    assert status["updated_at"]
    svc.mark_space_deleting(sid)


def test_a_heartbeat_written_after_the_read_is_not_overwritten(svc, monkeypatch):
    _seed(svc, "nh4", started_at=_ago(hours=13))
    real = svc._read_status_with_etag

    def read_then_heartbeat(space_id):
        result = real(space_id)
        monkeypatch.setattr(svc, "_read_status_with_etag", real)
        _seed(svc, space_id, started_at=_ago(hours=13), updated_at=_ago(), current_step="clone")
        return result

    monkeypatch.setattr(svc, "_read_status_with_etag", read_then_heartbeat)

    assert svc.get_analysis_status("nh4")["status"] == "ANALYZING"
    stored = svc._read_status("nh4")
    assert (stored["status"], stored["current_step"]) == ("ANALYZING", "clone")


def test_only_a_first_analysis_is_aged_from_its_start(svc):
    # A refresh record keeps the space's original started_at, which says nothing
    # about how long this run has been quiet.
    _seed(svc, "nh5", status="REFRESHING", started_at=_ago(days=30))

    assert svc.get_analysis_status("nh5")["status"] == "REFRESHING"


@pytest.mark.parametrize("state", ["FAILED", "DELETING"])
def test_a_worker_that_starts_late_leaves_an_ended_space_alone(svc, tmp_path, state):
    sid = f"nh-late-{state.lower()}"
    _seed(svc, sid, status=state)
    acquired = []

    svc._run_pipeline(sid, tmp_path / sid, False, False, lambda: acquired.append(sid))

    assert not acquired
    assert svc._read_status(sid)["status"] == state


def test_a_worker_whose_space_was_deleted_does_not_bring_it_back(svc, tmp_path):
    acquired = []

    svc._run_pipeline("nh-gone", tmp_path / "nh-gone", False, False, lambda: acquired.append(1))

    assert not acquired
    assert svc._read_status("nh-gone") is None


def test_a_space_deleted_just_before_the_heartbeat_stays_deleted(svc, tmp_path, monkeypatch):
    _seed(svc, "nh-del", started_at=_ago(minutes=1))
    real_write = svc._write_status
    acquired = []

    def delete_first(space_id, status, *, if_match=None):
        if if_match:
            svc.kb_manager.s3_client.delete_object(
                Bucket=svc.kb_manager._get_s3_bucket(), Key=f"spaces/{space_id}/status.json"
            )
        real_write(space_id, status, if_match=if_match)

    monkeypatch.setattr(svc, "_write_status", delete_first)

    svc._run_pipeline("nh-del", tmp_path / "nh-del", False, False, lambda: acquired.append(1))

    assert not acquired
    assert svc._read_status("nh-del") is None


def _fail_reads(svc, monkeypatch, times):
    real_get = svc.kb_manager.s3_client.get_object
    left = [times]

    def flaky(**kwargs):
        if kwargs["Key"].endswith("status.json") and left[0] > 0:
            left[0] -= 1
            raise ClientError({"Error": {"Code": "InternalError", "Message": "x"}}, "GetObject")
        return real_get(**kwargs)

    monkeypatch.setattr(svc.kb_manager.s3_client, "get_object", flaky)


@pytest.mark.parametrize("state, runs", [("ANALYZING", True), ("FAILED", False)])
def test_a_passing_read_error_does_not_decide_whether_the_worker_runs(
    svc, tmp_path, monkeypatch, state, runs
):
    sid = f"nh-flaky-{state.lower()}"
    _seed(svc, sid, status=state, started_at=_ago(minutes=1))
    acquired = []
    _fail_reads(svc, monkeypatch, times=2)

    svc._run_pipeline(sid, tmp_path / sid, False, False, lambda: acquired.append(1))

    assert bool(acquired) is runs


def test_a_worker_that_cannot_read_its_status_writes_nothing(svc, tmp_path, monkeypatch):
    _seed(svc, "nh-blind", started_at=_ago(minutes=1))
    before = svc._read_status("nh-blind")
    acquired = []
    with monkeypatch.context() as patched:
        patched.setattr("src.service.codekb_service.time.sleep", lambda seconds: None)
        _fail_reads(svc, patched, times=100)
        svc._run_pipeline(
            "nh-blind", tmp_path / "nh-blind", False, False, lambda: acquired.append(1)
        )

    assert not acquired
    assert svc._read_status("nh-blind") == before


def test_a_run_failed_while_its_worker_was_starting_stays_failed(svc, tmp_path, monkeypatch):
    _seed(svc, "nh-race", started_at=_ago(hours=13))
    real_write = svc._write_status
    acquired = []

    def fail_the_run_first(space_id, status, *, if_match=None):
        if if_match:
            real_write(space_id, {"space_id": space_id, "status": "FAILED"})
        real_write(space_id, status, if_match=if_match)

    monkeypatch.setattr(svc, "_write_status", fail_the_run_first)

    svc._run_pipeline("nh-race", tmp_path / "nh-race", False, False, lambda: acquired.append(1))

    assert not acquired
    assert svc._read_status("nh-race")["status"] == "FAILED"


def test_a_worker_outlasts_a_short_s3_outage(svc, tmp_path, monkeypatch):
    _seed(svc, "nh-outage", started_at=_ago(minutes=1))
    acquired, waited = [], []
    monkeypatch.setattr("src.service.codekb_service.time.sleep", waited.append)
    _fail_reads(svc, monkeypatch, times=6)

    svc._run_pipeline(
        "nh-outage", tmp_path / "nh-outage", False, False, lambda: acquired.append(1)
    )

    assert acquired
    assert sum(waited) >= 15


def test_delete_from_the_list_applies_the_stale_check(svc):
    # The list page deletes without reading the space's status first.
    _seed(svc, "nh6", started_at=_ago(hours=13))

    svc.mark_space_deleting("nh6")

    assert svc._read_status("nh6")["status"] == "DELETING"


def test_delete_still_refuses_a_live_run(svc):
    _seed(svc, "nh7", started_at=_ago(minutes=1))

    with pytest.raises(SpaceBusyError):
        svc.mark_space_deleting("nh7")

    assert svc._read_status("nh7")["status"] == "ANALYZING"


def test_a_conflicting_write_does_not_fail_the_status_read(svc, monkeypatch):
    # S3 answers 409 while another conditional write to the key is in flight.
    _seed(svc, "nh8", started_at=_ago(hours=13))

    def conflict(space_id, status, *, if_match=None):
        raise ClientError(
            {"Error": {"Code": "ConditionalRequestConflict", "Message": "x"}}, "PutObject"
        )

    monkeypatch.setattr(svc, "_write_status", conflict)

    status = svc.get_analysis_status("nh8")

    assert status["status"] == "ANALYZING"
    assert "error" not in status
