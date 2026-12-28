"""``space_id`` validation for POST /spaces/upload."""

from unittest.mock import patch

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from src.api import auth as auth_mod
from src.api.gates import gate_write
from src.api.routes import spaces
from src.service.codekb_service import (
    CodeKBService,
    generate_space_id,
    generate_space_id_from_name,
)

NAMES = [
    "My Cool Project",
    "payment-service",
    "",
    "   ",
    "日本語のプロジェクト",
    "🚀🚀",
    "a" * 200,
    "../x",
    "../../etc/passwd",
    "UPPER lower 123",
    "name with / and \\ and : and .",
    "-leading-dash-",
    "x\n",
    "ünïcödé-näme",
]

GIT_URLS = [
    "https://github.com/org/my-repo.git",
    "git@github.com:org/My_Cool_App.git",
    "https://github.com/org/" + "r" * 200 + ".git",
    "https://github.com/org/日本語.git",
    "https://github.com/org/..",
    "",
]


def _import_helper():
    from src.core.space_ids import is_valid_space_id

    return is_valid_space_id


def test_generated_ids_always_match():
    is_valid_space_id = _import_helper()
    generated = []
    for name in NAMES:
        generated += [generate_space_id_from_name(name) for _ in range(25)]
    for url in GIT_URLS:
        generated += [generate_space_id(url) for _ in range(25)]
    assert len(generated) >= 500
    bad = [g for g in generated if not is_valid_space_id(g)]
    assert bad == []
    # A name with no usable characters yields an id with a leading dash.
    assert any(g.startswith("-") for g in generated)


@pytest.mark.parametrize("length", range(1, 64))
def test_accepts_ids_of_every_length_from_1_to_63(length):
    assert _import_helper()("a" * length)


def test_rejects_empty_and_64_characters():
    is_valid_space_id = _import_helper()
    assert not is_valid_space_id("")
    assert not is_valid_space_id("a" * 64)


@pytest.mark.parametrize(
    "value",
    ["Abc", "a/b", "a.b", "a\\b", "a:b", "a b", "a\tb", "abc\n", "\nabc", "a_b", "é", "../x"],
)
def test_rejects_uppercase_slash_dot_backslash_colon_and_whitespace(value):
    assert not _import_helper()(value)


@pytest.mark.parametrize("value", [None, 1, b"abc", ["abc"], {"a": 1}])
def test_rejects_non_string(value):
    assert not _import_helper()(value)


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(spaces.router, prefix="/api/spaces")
    app.dependency_overrides[gate_write] = lambda: None
    return TestClient(app, raise_server_exceptions=False)


def _post(space_id: str, returned=None):
    svc = CodeKBService.instance()
    with (
        patch.object(auth_mod, "_REQUIRE_AUTH", False),
        patch("src.api.routes.spaces.zip_upload_enabled", return_value=True),
        patch.object(svc, "start_upload_analysis", return_value=returned or {}) as method,
    ):
        resp = _client().post("/api/spaces/upload", json={"space_id": space_id, "space_name": "Up"})
    return resp, method


@pytest.mark.parametrize("bad", ["", "a" * 64, "../x", "Has-Upper", "a/b", "a b"])
def test_upload_route_rejects_invalid_id_without_calling_the_service(bad):
    resp, method = _post(bad)
    assert resp.status_code == 400, resp.text
    assert resp.json()["detail"] == "Invalid space_id."
    method.assert_not_called()


@pytest.mark.parametrize("good", ["sp-up", "-b17ad056", "a" * 63])
def test_upload_route_passes_a_valid_id_through(good):
    resp, method = _post(good, returned={"space_id": good})
    assert resp.status_code == 201, resp.text
    method.assert_called_once()
    assert method.call_args.kwargs["space_id"] == good
