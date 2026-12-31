"""Service clients: authentication, authorization, MCP scoping and management.

Covers both directions for every control: an entitled caller succeeds, and an
unregistered client, a token without the service scope, a client outside its
hyperspaces, a non-admin, and a service client calling the REST API are denied.
"""

from __future__ import annotations

import asyncio
import base64
import time
from contextlib import ExitStack
from typing import Optional
from unittest.mock import MagicMock, patch

import pytest

import src.api.auth as auth_mod
from src.authz import repo_access
from src.authz.context import AuthContext
from src.authz.errors import HyperspaceAccessDenied, ReadDenied, WriteDenied
from src.serviceclients import cognito as sc_cognito
from src.serviceclients import registry as sc_registry

SCOPE = "codekb-test/mcp.read"
ADMIN_GROUP = "codekb-test-admins"
ISSUER = "https://cognito-idp.us-east-1.amazonaws.com/us-east-1_TestPool"
WEB_CLIENT = "webclient123"
SVC_CLIENT = "svcclient456"

ENV = {
    "CODEKB_SERVICE_CLIENT_SCOPE": SCOPE,
    "CODEKB_ADMIN_GROUP": ADMIN_GROUP,
    "CODEKB_COGNITO_USER_POOL_ID": "us-east-1_TestPool",
    "CODEKB_COGNITO_DOMAIN_URL": "https://codekb-test.auth.us-east-1.amazoncognito.com",
    "CODEKB_PUBLIC_DOMAIN": "codekb.example.com",
}


class FakeRegistry:
    """In-memory stand-in for ServiceClientRegistry."""

    def __init__(self, records: Optional[dict] = None) -> None:
        self.records = dict(records or {})
        self.deleted: list[str] = []
        self.fail_put = False

    def get(self, client_id, *, fresh=False):
        return self.records.get(client_id)

    def list(self):
        return list(self.records.values())

    def put(self, record):
        if self.fail_put:
            raise RuntimeError("S3 down")
        self.records[record["client_id"]] = record

    def delete(self, client_id):
        self.deleted.append(client_id)
        self.records.pop(client_id, None)


@pytest.fixture
def env(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    yield


@pytest.fixture
def registry(env):
    reg = FakeRegistry(
        {SVC_CLIENT: {"client_id": SVC_CLIENT, "name": "release-agents", "hyperspace_ids": ["retail"]}}
    )
    sc_registry.set_registry(reg)
    sc_cognito.clear_token_cache()
    yield reg
    sc_registry.set_registry(None)
    sc_cognito.clear_token_cache()


@pytest.fixture
def authz_on():
    with (
        patch("src.authz.startup.require_authorization", return_value=True),
        patch("src.authz.repo_access.require_authorization", return_value=True),
    ):
        yield


# ── signed tokens ───────────────────────────────────────────────────────────


@pytest.fixture
def signer():
    """Sign real RS256 tokens and make auth verify them with the matching key."""
    pytest.importorskip("jwt")
    import jwt as pyjwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    class _SigningKey:
        def __init__(self, k):
            self.key = k

    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = _SigningKey(key.public_key())

    def sign(**claims):
        now = int(time.time())
        payload = {"iss": ISSUER, "iat": now, "exp": now + 3600, **claims}
        return pyjwt.encode(payload, key, algorithm="RS256")

    with (
        patch.object(auth_mod, "_jwks_client", jwks),
        patch.object(auth_mod, "_COGNITO_ISSUER", ISSUER),
        patch.object(auth_mod, "_COGNITO_APP_CLIENT_IDS", [WEB_CLIENT]),
        patch.object(auth_mod, "_REQUIRE_AUTH", True),
    ):
        yield sign


def _service_token(sign, client_id=SVC_CLIENT, scope=SCOPE, **extra):
    return sign(token_use="access", client_id=client_id, sub=client_id, scope=scope, **extra)


def _request(path: str, authorization: str = ""):
    from starlette.requests import Request

    headers = [(b"authorization", authorization.encode())] if authorization else []
    return Request({"type": "http", "method": "POST", "path": path, "headers": headers})


# ── authentication ──────────────────────────────────────────────────────────


class TestServiceTokenVerification:
    def test_registered_client_with_scope_is_a_service_identity(self, signer, registry, authz_on):
        user = auth_mod.verify_token(_service_token(signer))
        assert user is not None and user.is_service
        assert user.service_client_id == SVC_CLIENT
        assert user.sub == f"service:{SVC_CLIENT}"

    def test_web_client_token_is_still_a_person(self, signer, registry, authz_on):
        token = signer(
            token_use="access",
            client_id=WEB_CLIENT,
            sub="person-1",
            username="alice",
            **{"cognito:groups": [ADMIN_GROUP]},
        )
        user = auth_mod.verify_token(token)
        assert user is not None and not user.is_service
        assert ADMIN_GROUP in user.groups

    def test_unregistered_client_is_refused(self, signer, registry, authz_on):
        assert auth_mod.verify_token(_service_token(signer, client_id="stranger")) is None

    def test_token_without_the_service_scope_is_refused(self, signer, registry, authz_on):
        assert auth_mod.verify_token(_service_token(signer, scope="openid email")) is None

    def test_token_with_a_user_is_not_a_service_identity(self, signer, registry, authz_on):
        assert auth_mod.verify_token(_service_token(signer, username="alice")) is None

    def test_refused_when_space_authorization_is_off(self, signer, registry):
        with patch("src.authz.startup.require_authorization", return_value=False):
            assert auth_mod.verify_token(_service_token(signer)) is None

    def test_refused_when_the_feature_is_disabled(self, signer, registry, authz_on, monkeypatch):
        monkeypatch.delenv("CODEKB_SERVICE_CLIENT_SCOPE")
        assert auth_mod.verify_token(_service_token(signer)) is None

    def test_expired_token_is_refused(self, signer, registry, authz_on):
        now = int(time.time())
        token = _service_token(signer, iat=now - 7200, exp=now - 3600)
        assert auth_mod.verify_token(token) is None


class TestServiceClientsAreMcpOnly:
    def test_bearer_service_token_works_on_mcp(self, signer, registry, authz_on):
        req = _request("/mcp/mcp", f"Bearer {_service_token(signer)}")
        user = auth_mod.get_current_user(req)
        assert user is not None and user.is_service

    def test_bearer_service_token_is_refused_on_the_rest_api(self, signer, registry, authz_on):
        req = _request("/api/spaces", f"Bearer {_service_token(signer)}")
        assert auth_mod.get_current_user(req) is None

    def test_basic_is_exchanged_on_mcp(self, signer, registry, authz_on):
        token = _service_token(signer)
        basic = sc_cognito.basic_credentials(SVC_CLIENT, "s3cret")
        with patch.object(sc_cognito, "_request_token", return_value=(token, 3600)) as call:
            user = auth_mod.get_current_user(_request("/mcp/mcp", f"Basic {basic}"))
        assert user is not None and user.service_client_id == SVC_CLIENT
        call.assert_called_once_with(SVC_CLIENT, "s3cret")

    def test_basic_is_ignored_outside_mcp(self, signer, registry, authz_on):
        basic = sc_cognito.basic_credentials(SVC_CLIENT, "s3cret")
        with patch.object(sc_cognito, "_request_token") as call:
            assert auth_mod.get_current_user(_request("/api/spaces", f"Basic {basic}")) is None
        call.assert_not_called()


# ── Basic exchange ──────────────────────────────────────────────────────────


class TestBasicExchange:
    def test_parse_rejects_malformed_values(self):
        assert sc_cognito.parse_basic_credentials("not base64!") is None
        assert sc_cognito.parse_basic_credentials(base64.b64encode(b"nocolon").decode()) is None
        assert sc_cognito.parse_basic_credentials(base64.b64encode(b"bad id:x").decode()) is None
        assert sc_cognito.parse_basic_credentials(base64.b64encode(b"abc:").decode()) is None
        good = sc_cognito.basic_credentials("abc123", "p:ss")
        assert sc_cognito.parse_basic_credentials(good) == ("abc123", "p:ss")

    def test_unregistered_client_never_reaches_cognito(self, registry):
        basic = sc_cognito.basic_credentials("stranger", "x")
        with patch.object(sc_cognito, "_request_token") as call:
            assert sc_cognito.exchange_basic_credentials(basic) is None
        call.assert_not_called()

    def test_token_is_cached_until_near_expiry(self, registry):
        basic = sc_cognito.basic_credentials(SVC_CLIENT, "s3cret")
        with patch.object(sc_cognito, "_request_token", return_value=("tok", 3600)) as call:
            assert sc_cognito.exchange_basic_credentials(basic) == "tok"
            assert sc_cognito.exchange_basic_credentials(basic) == "tok"
        assert call.call_count == 1

    def test_token_close_to_expiry_is_renewed(self, registry):
        basic = sc_cognito.basic_credentials(SVC_CLIENT, "s3cret")
        with patch.object(
            sc_cognito, "_request_token", side_effect=[("old", 60), ("new", 3600)]
        ) as call:
            assert sc_cognito.exchange_basic_credentials(basic) == "old"
            assert sc_cognito.exchange_basic_credentials(basic) == "new"
        assert call.call_count == 2

    def test_a_refusal_is_remembered(self, registry):
        basic = sc_cognito.basic_credentials(SVC_CLIENT, "wrong")
        with patch.object(sc_cognito, "_request_token", return_value=None) as call:
            assert sc_cognito.exchange_basic_credentials(basic) is None
            assert sc_cognito.exchange_basic_credentials(basic) is None
        assert call.call_count == 1

    def test_a_different_secret_is_not_served_from_the_cache(self, registry):
        good = sc_cognito.basic_credentials(SVC_CLIENT, "s3cret")
        wrong = sc_cognito.basic_credentials(SVC_CLIENT, "guess")
        with patch.object(sc_cognito, "_request_token", side_effect=[("tok", 3600), None]):
            assert sc_cognito.exchange_basic_credentials(good) == "tok"
            assert sc_cognito.exchange_basic_credentials(wrong) is None


# ── authorization ───────────────────────────────────────────────────────────


def _hyperspaces(configs: dict):
    svc = MagicMock()
    svc.read_hyperspace_config.side_effect = lambda hs: configs.get(hs)
    return svc


def _service_ctx(svc) -> AuthContext:
    return AuthContext(
        sub=f"service:{SVC_CLIENT}", email="service:release-agents", service=svc,
        service_client_id=SVC_CLIENT,
    )


PUBLIC = {"space_id": "shop", "git_url": "https://github.com/o/shop", "visibility": "public"}
PRIVATE = {"space_id": "vault", "git_url": "https://github.com/o/vault", "visibility": "private"}
OUTSIDE = {"space_id": "other", "git_url": "https://github.com/o/other", "visibility": "public"}


class TestServiceAuthorization:
    @pytest.fixture
    def svc(self, registry):
        registry.records[SVC_CLIENT]["hyperspace_ids"] = ["retail", "gone"]
        return _hyperspaces({"retail": {"space_ids": ["shop", "vault"]}})

    def test_grant_is_the_members_of_existing_hyperspaces(self, svc):
        ctx = _service_ctx(svc)
        assert ctx.granted_space_ids() == {"shop", "vault"}
        assert ctx.granted_hyperspace_ids() == {"retail"}

    def test_unregistered_client_has_no_grant(self, svc, registry):
        registry.records.clear()
        assert _service_ctx(svc).granted_space_ids() == frozenset()

    def test_reads_a_public_member(self, svc, authz_on):
        repo_access.can_read(_service_ctx(svc), PUBLIC)

    def test_denied_a_space_outside_its_hyperspaces(self, svc, authz_on):
        with pytest.raises(ReadDenied):
            repo_access.can_read(_service_ctx(svc), OUTSIDE)

    def test_denied_a_private_member(self, svc, authz_on):
        with patch.object(repo_access, "repo_level", return_value=None):
            with pytest.raises(ReadDenied):
                repo_access.can_read(_service_ctx(svc), PRIVATE)

    def test_denied_a_record_without_space_id(self, svc, authz_on):
        with pytest.raises(ReadDenied):
            repo_access.can_read(_service_ctx(svc), {"visibility": "public"})

    def test_never_writes(self, svc, authz_on):
        with pytest.raises(WriteDenied):
            repo_access.can_write(_service_ctx(svc), PUBLIC)

    def test_a_person_is_unaffected(self, svc, authz_on):
        repo_access.can_read(AuthContext(sub="person-1", email="p@x.com", service=svc), OUTSIDE)


# ── MCP hyperspace tools ────────────────────────────────────────────────────


class TestMcpHyperspaceScoping:
    HYPERSPACES = [
        {"hyperspace_id": "retail", "name": "Retail", "space_ids": ["shop"]},
        {"hyperspace_id": "public", "name": "Public", "space_ids": ["other"]},
    ]

    def _run_list(self, actx):
        from src.mcp.tools import query_tools

        svc = MagicMock()
        svc.list_hyperspaces.return_value = self.HYPERSPACES
        with (
            patch("src.mcp.tools.common._auth_context", return_value=actx),
            patch("src.mcp.tools.query_tools.CodeKBService.instance", return_value=svc),
        ):
            return asyncio.run(query_tools.list_hyperspaces(ctx=MagicMock()))

    def test_service_client_lists_only_its_hyperspaces(self, registry):
        actx = _service_ctx(_hyperspaces({"retail": {"space_ids": ["shop"]}}))
        out = self._run_list(actx)
        assert '"retail"' in out and '"public"' not in out

    def test_person_lists_every_hyperspace(self, registry):
        out = self._run_list(AuthContext(sub="p", email="p@x.com"))
        assert '"retail"' in out and '"public"' in out

    def test_service_client_is_denied_details_of_another_hyperspace(self, registry):
        from src.mcp.tools.common import gate_service_hyperspace

        actx = _service_ctx(_hyperspaces({"retail": {"space_ids": ["shop"]}}))
        with patch("src.mcp.tools.common._auth_context", return_value=actx):
            gate_service_hyperspace(MagicMock(), "retail")
            with pytest.raises(HyperspaceAccessDenied):
                gate_service_hyperspace(MagicMock(), "public")


# ── admin and management routes ─────────────────────────────────────────────


ADMIN = auth_mod.UserIdentity(email="admin@x.com", sub="admin-1", groups=frozenset({ADMIN_GROUP}))
MEMBER = auth_mod.UserIdentity(email="member@x.com", sub="member-1")
SERVICE = auth_mod.UserIdentity(
    email="service:release-agents", sub=f"service:{SVC_CLIENT}", service_client_id=SVC_CLIENT,
    groups=frozenset({ADMIN_GROUP}),
)


class TestIsAdmin:
    def test_member_of_the_admin_group(self, env):
        assert auth_mod.is_admin(ADMIN)

    def test_not_in_the_group(self, env):
        assert not auth_mod.is_admin(MEMBER)

    def test_service_client_is_never_admin(self, env):
        assert not auth_mod.is_admin(SERVICE)

    def test_nobody_is_admin_without_a_configured_group(self, env, monkeypatch):
        monkeypatch.delenv("CODEKB_ADMIN_GROUP")
        assert not auth_mod.is_admin(ADMIN)


class _Routes:
    def __init__(self, user, registry, hyperspaces=("retail", "education")):
        from fastapi import FastAPI
        from starlette.testclient import TestClient

        from src.api.routes import service_clients

        self.admin = MagicMock()
        self.admin.create.return_value = ("newclient789", "the-secret")
        svc = _hyperspaces({h: {"space_ids": []} for h in hyperspaces})
        self.stack = ExitStack()
        self.stack.enter_context(
            patch("src.api.routes.service_clients.require_current_user", return_value=user)
        )
        self.stack.enter_context(patch("src.api.auth.require_current_user", return_value=user))
        self.stack.enter_context(
            patch("src.api.routes.service_clients._admin_client", return_value=self.admin)
        )
        self.stack.enter_context(
            patch("src.api.routes.service_clients.CodeKBService.instance", return_value=svc)
        )
        app = FastAPI()
        app.include_router(service_clients.router, prefix="/api/service-clients")
        self.client = TestClient(app, raise_server_exceptions=False)
        self.registry = registry

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stack.close()


class TestManagementRoutes:
    def test_capabilities(self, registry):
        with _Routes(ADMIN, registry) as r:
            assert r.client.get("/api/service-clients/capabilities").json() == {
                "enabled": True, "is_admin": True,
            }
        with _Routes(MEMBER, registry) as r:
            assert r.client.get("/api/service-clients/capabilities").json()["is_admin"] is False

    def test_disabled_feature_returns_404(self, registry, monkeypatch):
        monkeypatch.delenv("CODEKB_SERVICE_CLIENT_SCOPE")
        with _Routes(ADMIN, registry) as r:
            assert r.client.get("/api/service-clients").status_code == 404

    @pytest.mark.parametrize("user", [MEMBER, SERVICE], ids=["member", "service"])
    def test_non_admins_are_refused_everything(self, registry, user):
        with _Routes(user, registry) as r:
            assert r.client.get("/api/service-clients").status_code == 403
            body = {"name": "x", "hyperspace_ids": ["retail"]}
            assert r.client.post("/api/service-clients", json=body).status_code == 403
            put = {"hyperspace_ids": ["retail"]}
            assert r.client.put(f"/api/service-clients/{SVC_CLIENT}", json=put).status_code == 403
            assert r.client.delete(f"/api/service-clients/{SVC_CLIENT}").status_code == 403
        r.admin.create.assert_not_called()
        assert registry.deleted == []

    def test_admin_lists_clients_without_secrets(self, registry):
        with _Routes(ADMIN, registry) as r:
            resp = r.client.get("/api/service-clients")
        assert resp.status_code == 200
        assert resp.json()[0]["client_id"] == SVC_CLIENT
        assert "client_secret" not in resp.json()[0]

    def test_create_returns_the_secret_once(self, registry):
        with _Routes(ADMIN, registry) as r:
            resp = r.client.post(
                "/api/service-clients", json={"name": "Release agents", "hyperspace_ids": ["retail"]}
            )
        assert resp.status_code == 201
        body = resp.json()
        assert body["client_id"] == "newclient789"
        assert body["client_secret"] == "the-secret"
        assert body["basic_credentials"] == sc_cognito.basic_credentials("newclient789", "the-secret")
        assert body["scope"] == SCOPE
        assert body["mcp_url"] == "https://codekb.example.com/mcp/mcp"
        assert resp.headers["cache-control"] == "no-store"
        stored = registry.records["newclient789"]
        assert stored["hyperspace_ids"] == ["retail"] and stored["created_by_sub"] == "admin-1"
        assert "the-secret" not in str(stored)

    def test_create_rejects_unknown_hyperspaces_and_bad_names(self, registry):
        with _Routes(ADMIN, registry) as r:
            unknown = {"name": "x", "hyperspace_ids": ["nope"]}
            assert r.client.post("/api/service-clients", json=unknown).status_code == 400
            empty = {"name": "x", "hyperspace_ids": []}
            assert r.client.post("/api/service-clients", json=empty).status_code == 400
            bad = {"name": "<script>", "hyperspace_ids": ["retail"]}
            assert r.client.post("/api/service-clients", json=bad).status_code == 400
        r.admin.create.assert_not_called()

    def test_create_removes_the_cognito_client_if_the_registry_write_fails(self, registry):
        registry.fail_put = True
        with _Routes(ADMIN, registry) as r:
            resp = r.client.post(
                "/api/service-clients", json={"name": "x", "hyperspace_ids": ["retail"]}
            )
        assert resp.status_code == 500
        r.admin.delete.assert_called_once_with("newclient789")

    def test_update_replaces_hyperspaces(self, registry):
        with _Routes(ADMIN, registry) as r:
            resp = r.client.put(
                f"/api/service-clients/{SVC_CLIENT}", json={"hyperspace_ids": ["education"]}
            )
        assert resp.status_code == 200
        assert registry.records[SVC_CLIENT]["hyperspace_ids"] == ["education"]

    def test_unknown_client_id_is_404_and_never_touches_cognito(self, registry):
        with _Routes(ADMIN, registry) as r:
            put = {"hyperspace_ids": ["retail"]}
            assert r.client.put(f"/api/service-clients/{WEB_CLIENT}", json=put).status_code == 404
            assert r.client.delete(f"/api/service-clients/{WEB_CLIENT}").status_code == 404
        r.admin.delete.assert_not_called()

    def test_delete_removes_registry_then_cognito(self, registry):
        with _Routes(ADMIN, registry) as r:
            resp = r.client.delete(f"/api/service-clients/{SVC_CLIENT}")
        assert resp.status_code == 204
        assert registry.deleted == [SVC_CLIENT]
        r.admin.delete.assert_called_once_with(SVC_CLIENT)


# ── registry on S3 ──────────────────────────────────────────────────────────


class TestRegistryOnS3:
    @pytest.fixture
    def real_registry(self, mock_s3):
        from src.persistence.knowledge_base_manager import KnowledgeBaseManager

        return sc_registry.ServiceClientRegistry(KnowledgeBaseManager())

    def test_round_trip(self, real_registry):
        record = {"client_id": "abc123", "name": "n", "hyperspace_ids": ["h"], "created_at": "1"}
        real_registry.put(record)
        assert real_registry.get("abc123", fresh=True) == record
        assert any(r["client_id"] == "abc123" for r in real_registry.list())
        real_registry.delete("abc123")
        assert real_registry.get("abc123", fresh=True) is None

    def test_invalid_ids_never_reach_s3(self, real_registry):
        assert real_registry.get("../users/x") is None
        with pytest.raises(ValueError):
            real_registry.delete("../users/x")
