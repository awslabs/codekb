import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI, HTTPException
from starlette.testclient import TestClient

from src.api.gates import gate_write
from src.api.routes import analysis
from src.service.codekb_service import CodeKBService, ServiceError
from src.vector.s3_vectors_client import S3VectorsClient
from src.vector.topdown_summarizer import TopDownSummarizer
from test.bedrock_fakes import CapturingBedrockClient, anthropic_body

SPACE = "resume-synthetic"
SAVED, MISSING, OMITTED = (f"{SPACE}::{name}" for name in ("saved", "missing", "omitted"))
CREATION = {"totals": {"input": 10, "output": 5, "total": 15}}


@pytest.fixture
def resume(monkeypatch):
    service = CodeKBService.instance()
    vectors = {SAVED: "Existing description"}
    usage = {"input_tokens": 23, "output_tokens": 7}
    action = CapturingBedrockClient(
        anthropic_body(
            json.dumps({MISSING: "New description", SAVED: "Do not replace", OMITTED: "Ignore"}),
            usage=usage,
        )
    )
    slot = Mock()
    slot.submit.side_effect = lambda worker, *args: worker(*args)

    @contextmanager
    def reserve(*args):
        yield slot

    monkeypatch.setattr("src.service.codekb_service.pipeline_pool", lambda: Mock(reserve=reserve))
    monkeypatch.setattr(TopDownSummarizer, "_get_bedrock_client", lambda self: action)
    monkeypatch.setattr(service, "get_call_depths", lambda sid: {SAVED: 0, MISSING: 0, OMITTED: 0})
    monkeypatch.setattr(service, "get_max_depth", lambda sid: 0)
    monkeypatch.setattr(
        service,
        "get_components_by_depth",
        lambda sid, depth: list(service.get_call_depths(sid)) if depth == 0 else [],
    )
    monkeypatch.setattr(
        TopDownSummarizer,
        "_eligible_components",
        lambda self, ids, **kwargs: [cid for cid in ids if cid != OMITTED],
    )

    def graph(cid):
        return {
            "id": cid,
            "type": "function",
            "source": f"def synthetic():\n    body for {cid}",
            "calls": [],
        }

    monkeypatch.setattr(
        service,
        "get_call_graph_with_source_diagnosed",
        lambda sid, cid, depth: ({**graph(cid), "calls": [graph(SAVED), graph(OMITTED)]}, None),
    )
    lookup = Mock(
        side_effect=lambda keys, **kw: {key: vectors[key] for key in keys if key in vectors}
    )
    monkeypatch.setattr(S3VectorsClient, "get_descriptions", lookup)

    def store(sid, cid, text):
        vectors[cid] = text
        return "Stored"

    embed = Mock(side_effect=store)
    monkeypatch.setattr(service, "index_component_description", embed)
    return service, vectors, action, lookup, embed, slot


def seed(service, acquire="clone"):
    status = {
        "space_id": SPACE,
        "status": "FAILED",
        "error": "A test failure",
        "token_usage": {"space_creation": CREATION},
        "pipeline_steps": [
            {"step": name, "status": state}
            for name, state in (
                (acquire, "completed"),
                ("analyze", "completed"),
                ("summarize", "failed"),
                ("save", "completed"),
            )
        ],
    }
    service.write_status(SPACE, status)
    return status


@pytest.mark.parametrize("acquire", ["clone", "extract"])
def test_resume_repairs_only_missing_summary(resume, acquire):
    service, vectors, action, lookup, embed, _ = resume
    seed(service, acquire)
    assert service.get_analysis_status(SPACE)["can_resume_summarization"]
    assert service.resume_summarization(SPACE)["status"] == "SUBMITTED"
    status = service.get_analysis_status(SPACE)
    assert status["status"] == "READY"
    assert status["summarize_coverage"] == "2/2"
    assert status["vector_count"] == 2
    assert not status["can_resume_summarization"]
    assert "error" not in status
    assert status["token_usage"]["space_creation"] == CREATION
    assert status["token_usage"]["space_resume"]["cumulative"]["totals"]["total"] == 30
    assert vectors == {SAVED: "Existing description", MISSING: "New description"}
    lookup.assert_called_once_with(sorted([SAVED, MISSING]), require_description=True)
    embed.assert_called_once_with(SPACE, MISSING, "New description")
    prompt = action.sent_body()["messages"][0]["content"]
    assert "Existing description" in prompt
    assert f"body for {SAVED}" not in prompt
    assert f"body for {OMITTED}" not in prompt
    assert action.calls == 1


@pytest.mark.parametrize("failure", [False, True])
def test_resume_no_model_calls_when_all_saved_or_read_fails(resume, failure):
    service, vectors, action, lookup, embed, _ = resume
    seed(service)
    if failure:
        lookup.side_effect = RuntimeError("Storage unavailable")
    else:
        vectors[MISSING] = "Already written"
    service.resume_summarization(SPACE)
    status = service.get_analysis_status(SPACE)
    assert status["status"] == ("FAILED" if failure else "READY")
    assert status["can_resume_summarization"] is failure
    assert status["token_usage"] == {"space_creation": CREATION}
    assert not action.calls
    embed.assert_not_called()


def test_partial_resume_is_retryable_and_preserves_usage(resume):
    service, vectors, _, _, embed, _ = resume
    seed(service)
    embed.side_effect = RuntimeError("An embedding failed")
    service.resume_summarization(SPACE)
    status = service.get_analysis_status(SPACE)
    assert status["status"] == "FAILED"
    assert status["can_resume_summarization"]
    assert status["summarize_coverage"] == "1/2"
    assert MISSING not in vectors
    first_usage = status["token_usage"]["space_resume"]["cumulative"]["totals"]["total"]

    def store(sid, cid, desc):
        vectors[cid] = desc
        return "Stored"

    embed.side_effect = store
    service.resume_summarization(SPACE)
    status = service.read_status(SPACE)
    assert status["status"] == "READY"
    assert status["token_usage"]["space_resume"]["cumulative"]["totals"]["total"] > first_usage
    assert status["token_usage"]["space_creation"] == CREATION


def test_concurrent_claim_and_stale_worker_cannot_override_new_attempt(resume):
    service, _, action, _, _, slot = resume
    seed(service)
    prior, etag = service._read_status_with_etag(SPACE)
    slot.submit.side_effect = None
    service.resume_summarization(SPACE)
    old_worker, *old_args = slot.submit.call_args.args
    with patch.object(service, "_read_status_with_etag", return_value=(prior, etag)):
        with pytest.raises(ServiceError) as error:
            service.resume_summarization(SPACE)
    assert error.value.status_code == 409
    assert slot.submit.call_count == 1
    active = service.read_status(SPACE)
    active["updated_at"] = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    service.write_status(SPACE, active)
    assert service.get_analysis_status(SPACE)["can_resume_summarization"]
    service.resume_summarization(SPACE)

    old_worker(*old_args)
    status = service.read_status(SPACE)
    assert status["status"] == "SUMMARIZING"
    assert status["summarization_resume_id"] != active["summarization_resume_id"]
    assert not action.calls


def test_submit_failure_restores_status(resume):
    service, _, _, _, _, slot = resume
    original = seed(service)
    slot.submit.side_effect = RuntimeError("Cannot start thread")
    with pytest.raises(RuntimeError, match="Cannot start"):
        service.resume_summarization(SPACE)
    assert service.read_status(SPACE) == original


def test_stale_worker_does_not_embed_a_late_model_response(resume, monkeypatch):
    service, _, action, _, embed, _ = resume
    seed(service)
    original_invoke = action.invoke_model

    def invoke_then_lose_claim(**kwargs):
        response = original_invoke(**kwargs)
        next_status = service.read_status(SPACE)
        next_status["summarization_resume_id"] = "new-worker"
        service.write_status(SPACE, next_status)
        return response

    monkeypatch.setattr(action, "invoke_model", invoke_then_lose_claim)
    service.resume_summarization(SPACE)
    assert action.calls == 1
    embed.assert_not_called()
    assert service.read_status(SPACE)["summarization_resume_id"] == "new-worker"


def test_resume_route_uses_write_gate_and_rejects_ineligible(resume, monkeypatch):
    service, _, _, _, _, slot = resume
    slot.submit.side_effect = None
    status = seed(service)
    status["pipeline_steps"][-1]["status"] = "failed"
    service.write_status(SPACE, status)
    monkeypatch.setattr(analysis, "require_current_user", Mock())
    app = FastAPI()
    app.include_router(analysis.router)

    def deny():
        raise HTTPException(403)

    with TestClient(app) as client:
        path = f"/{SPACE}/resume-summarization"
        app.dependency_overrides[gate_write] = deny
        assert client.post(path).status_code == 403
        app.dependency_overrides[gate_write] = lambda: None
        assert client.post(path).status_code == 409
        seed(service)
        assert client.post(path).status_code == 202
    slot.submit.assert_called_once()
