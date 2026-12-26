"""The status endpoint must not discard the service's slow-progress warning."""

from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes import analysis


@pytest.mark.parametrize("warning", ["No progress for this step yet.", None])
def test_status_returns_optional_warning(monkeypatch, warning):
    app = FastAPI()
    app.include_router(analysis.router)
    app.dependency_overrides[analysis.gate_read] = lambda: None
    monkeypatch.setattr(analysis, "require_current_user", lambda request: None)
    response = {"space_id": "demo", "status": "SUMMARIZING"}
    if warning:
        response["warning"] = warning
    service = Mock()
    service.get_analysis_status.return_value = response
    monkeypatch.setattr(analysis.CodeKBService, "instance", lambda: service)

    client = TestClient(app)
    result = client.get("/demo/status")
    assert result.status_code == 200
    assert result.json().get("warning") == warning
    schemas = client.get("/openapi.json").json()["components"]["schemas"]
    assert "warning" in schemas["AnalysisStatus"]["properties"]
