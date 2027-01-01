"""An overview run that produces no document ends ``failed``, not ``completed``.

When Bedrock refuses every call (model access not granted, a missing IAM
permission, throttling), the generators catch each error and return an empty
document list. The run must then be recorded as failed with the reason, the
same as a run that raised, instead of ``completed`` with an empty catalog.
"""

import json

import pytest
from botocore.exceptions import ClientError

from src.service.codekb_service import CodeKBService
from src.vector.hyperspace_overview_generator import HyperspaceOverviewGenerator
from src.vector.space_overview_generator import SpaceOverviewGenerator


# A refusal names the caller's role and account; readers of the space or
# hyperspace must not receive it.
_REFUSAL = "User: arn:aws:sts::<account>:assumed-role/app/task is not authorized"


def _denied() -> ClientError:
    """What the Bedrock client raises when model access is not granted."""
    return ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": _REFUSAL}},
        "ConverseStream",
    )


def _deny(*_args, **_kwargs):
    raise _denied()


def _put_json(svc: CodeKBService, key: str, doc: dict) -> None:
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(),
        Key=key,
        Body=json.dumps(doc).encode("utf-8"),
        ContentType="application/json",
    )


def _seed_space(svc: CodeKBService, space_id: str, **extra) -> None:
    doc = {"space_id": space_id, "status": "READY", "space_name": space_id, **extra}
    _put_json(svc, f"spaces/{space_id}/status.json", doc)


@pytest.fixture
def svc():
    return CodeKBService.instance()


def test_space_overview_fails_when_exploration_is_refused(svc, monkeypatch):
    _seed_space(svc, "nd1")
    monkeypatch.setattr(SpaceOverviewGenerator, "_explore_codebase", _deny)

    assert svc._run_space_overview("nd1") is None

    status = svc._read_status("nd1")
    assert status["overview_status"] == "failed"
    assert "AccessDeniedException" in status["overview_error"]
    assert "arn:aws" not in status["overview_error"]
    assert status["space_overview_docs"] == []


def test_space_overview_fails_when_every_document_is_refused(svc, monkeypatch):
    _seed_space(svc, "nd2")
    monkeypatch.setattr(SpaceOverviewGenerator, "_explore_codebase", lambda self: "report")
    monkeypatch.setattr(SpaceOverviewGenerator, "_generate_doc_from_context", _deny)

    assert svc._run_space_overview("nd2") is None

    status = svc._read_status("nd2")
    assert status["overview_status"] == "failed"
    assert "AccessDeniedException" in status["overview_error"]
    assert "arn:aws" not in status["overview_error"]
    assert status["space_overview_docs"] == []


def test_text_that_looks_like_a_provider_error_is_not_stored(svc, monkeypatch):
    _seed_space(svc, "nd7")

    def boom(*_args, **_kwargs):
        raise RuntimeError("An error occurred (SomethingInternal) while reading /srv/app")

    monkeypatch.setattr(SpaceOverviewGenerator, "_explore_codebase", boom)

    svc._run_space_overview("nd7")

    error = svc._read_status("nd7")["overview_error"]
    assert "exploration" in error
    assert "SomethingInternal" not in error


def test_the_code_of_a_wrapped_provider_error_is_kept(svc, monkeypatch):
    _seed_space(svc, "nd8")

    def wrapped(*_args, **_kwargs):
        raise RuntimeError("the event loop failed") from _denied()

    monkeypatch.setattr(SpaceOverviewGenerator, "_explore_codebase", wrapped)

    svc._run_space_overview("nd8")

    assert "AccessDeniedException" in svc._read_status("nd8")["overview_error"]


def test_space_overview_with_one_document_completes(svc, monkeypatch):
    _seed_space(svc, "nd3")
    monkeypatch.setattr(SpaceOverviewGenerator, "_explore_codebase", lambda self: "report")

    def one_doc(self, doc_key, report):
        if doc_key == "business_overview":
            return "Business overview"
        raise _denied()

    monkeypatch.setattr(SpaceOverviewGenerator, "_generate_doc_from_context", one_doc)

    stats = svc._run_space_overview("nd3")

    assert stats["generated"] == 1
    status = svc._read_status("nd3")
    assert status["overview_status"] == "completed"
    assert [d["key"] for d in status["space_overview_docs"]] == ["business_overview"]


def test_space_overview_success_clears_an_earlier_error(svc, monkeypatch):
    _seed_space(svc, "nd4", overview_status="failed", overview_error="earlier failure")
    monkeypatch.setattr(SpaceOverviewGenerator, "_explore_codebase", lambda self: "report")
    monkeypatch.setattr(
        SpaceOverviewGenerator, "_generate_doc_from_context", lambda self, key, report: key
    )

    svc._run_space_overview("nd4")

    status = svc._read_status("nd4")
    assert status["overview_status"] == "completed"
    assert "overview_error" not in status


def test_hyperspace_overview_fails_when_every_document_is_refused(svc, monkeypatch):
    # The member already has a Space Overview, so only the synthesis calls run.
    doc_path = "spaces/nd5/docs/business_overview.md"
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(), Key=doc_path, Body=b"Member overview"
    )
    _seed_space(
        svc,
        "nd5",
        space_overview_docs=[
            {"key": "business_overview", "title": "Business Overview", "s3_path": doc_path}
        ],
    )
    _put_json(
        svc,
        svc._hyperspace_s3_key("hsnd"),
        {"hyperspace_id": "hsnd", "name": "hsnd", "space_ids": ["nd5"]},
    )
    monkeypatch.setattr(HyperspaceOverviewGenerator, "_generate_doc", _deny)

    assert svc._run_hyperspace_overview("hsnd") is None

    cfg = svc._read_hyperspace("hsnd")
    assert cfg["overview_status"] == "failed"
    assert "AccessDeniedException" in cfg["overview_error"]
    assert "arn:aws" not in cfg["overview_error"]
    assert cfg["hyperspace_overview_docs"] == []


def test_hyperspace_run_continues_when_one_member_produces_no_document(svc, monkeypatch):
    doc_path = "spaces/nd6a/docs/business_overview.md"
    svc.kb_manager.s3_client.put_object(
        Bucket=svc.kb_manager._get_s3_bucket(), Key=doc_path, Body=b"Member overview"
    )
    _seed_space(
        svc,
        "nd6a",
        space_overview_docs=[
            {"key": "business_overview", "title": "Business Overview", "s3_path": doc_path}
        ],
    )
    _seed_space(svc, "nd6b")  # has no overview yet, and generating it is refused
    _put_json(
        svc,
        svc._hyperspace_s3_key("hsnd6"),
        {"hyperspace_id": "hsnd6", "name": "hsnd6", "space_ids": ["nd6a", "nd6b"]},
    )
    monkeypatch.setattr(SpaceOverviewGenerator, "_explore_codebase", _deny)
    monkeypatch.setattr(HyperspaceOverviewGenerator, "_generate_doc", lambda *_args: "Synthesis")

    svc._run_hyperspace_overview("hsnd6")

    assert svc._read_status("nd6b")["overview_status"] == "failed"
    assert svc._read_hyperspace("hsnd6")["overview_status"] == "completed"


def test_hyperspace_error_names_the_members_whose_runs_failed(svc, monkeypatch):
    _seed_space(svc, "nd7a")
    _seed_space(svc, "nd7b")
    _put_json(
        svc,
        svc._hyperspace_s3_key("hsnd7"),
        {"hyperspace_id": "hsnd7", "name": "hsnd7", "space_ids": ["nd7a", "nd7b"]},
    )
    monkeypatch.setattr(SpaceOverviewGenerator, "_explore_codebase", _deny)

    svc._run_hyperspace_overview("hsnd7")

    status = svc._read_hyperspace("hsnd7")
    assert status["overview_status"] == "failed"
    # Telling the user to generate them would repeat the step that just failed.
    assert "Generate Space Overviews" not in status["overview_error"]
    assert "nd7a, nd7b" in status["overview_error"]
    assert "arn:aws" not in status["overview_error"]
