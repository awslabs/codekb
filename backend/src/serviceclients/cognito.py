"""Cognito side of service clients: app-client lifecycle and token exchange.

``CognitoClientAdmin`` creates and deletes the client-credentials app clients.
``exchange_basic_credentials`` turns an ``Authorization: Basic`` value into a
Cognito access token, so a caller that can only send fixed headers still gets
short-lived, automatically renewed tokens. Cognito verifies the secret; CodeKB
never stores it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import threading
import time
from collections import OrderedDict
from typing import Any, Optional

from ..core.logging_utils import get_logger
from . import cognito_region, service_scope, token_url, user_pool_id
from .registry import get_registry, is_valid_client_id

logger = get_logger(__name__)

# Access-token lifetime for service clients. Short, because a revoked client's
# already-issued tokens stay signature-valid until they expire (the registry
# check stops them sooner, within its cache TTL).
ACCESS_TOKEN_MINUTES = 60

# Re-exchange this long before a cached token expires.
_REFRESH_MARGIN_SECONDS = 120
# How long a failed exchange is remembered, so wrong credentials can't make
# CodeKB call Cognito on every request.
_NEGATIVE_TTL_SECONDS = 30
_CACHE_MAX_ENTRIES = 256
_EXCHANGE_TIMEOUT_SECONDS = 5
_MAX_SECRET_LENGTH = 512

# The exchange's log lines name the event ("token exchange") and record only the
# client id (a public identifier), the HTTP status, the OAuth error code or an
# exception type, never the secret or a token; the nosemgrep markers below say
# so for the logger-credential-disclosure rule, which matches on the word.

_NAME_SLUG_RE = re.compile(r"[^a-z0-9-]+")


class CognitoClientAdmin:
    """Creates and deletes the service clients' Cognito app clients."""

    def __init__(self, client: Any = None) -> None:
        self._client = client

    @property
    def cognito(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("cognito-idp", region_name=cognito_region())
        return self._client

    def create(self, name: str) -> tuple[str, str]:
        """Create a client-credentials app client. Returns ``(client_id, secret)``."""
        slug = _NAME_SLUG_RE.sub("-", name.lower()).strip("-")[:100] or "client"
        resp = self.cognito.create_user_pool_client(
            UserPoolId=user_pool_id(),
            ClientName=f"codekb-svc-{slug}",
            GenerateSecret=True,
            AllowedOAuthFlows=["client_credentials"],
            AllowedOAuthScopes=[service_scope()],
            AllowedOAuthFlowsUserPoolClient=True,
            AccessTokenValidity=ACCESS_TOKEN_MINUTES,
            TokenValidityUnits={"AccessToken": "minutes"},
            EnableTokenRevocation=True,
            PreventUserExistenceErrors="ENABLED",
        )
        client = resp["UserPoolClient"]
        return client["ClientId"], client["ClientSecret"]

    def delete(self, client_id: str) -> None:
        """Delete the app client. An already-deleted client is not an error."""
        try:
            self.cognito.delete_user_pool_client(UserPoolId=user_pool_id(), ClientId=client_id)
        except self.cognito.exceptions.ResourceNotFoundException:
            logger.info("service client %s was already deleted in Cognito", client_id)


def basic_credentials(client_id: str, client_secret: str) -> str:
    """The ``Authorization: Basic`` value for a client id and secret."""
    return base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()


def parse_basic_credentials(value: str) -> Optional[tuple[str, str]]:
    """``(client_id, secret)`` from a Basic value, or None when malformed."""
    try:
        decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    client_id, sep, secret = decoded.partition(":")
    if not sep or not is_valid_client_id(client_id):
        return None
    if not secret or len(secret) > _MAX_SECRET_LENGTH:
        return None
    return client_id, secret


class _TokenCache:
    """Bounded cache of exchanged tokens and recent failures.

    Keys are a SHA-256 of the client id and secret, so the secret is never held
    in memory beyond the request that carried it.
    """

    def __init__(self) -> None:
        self._tokens: OrderedDict[str, tuple[float, str]] = OrderedDict()
        self._failures: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def key(client_id: str, secret: str) -> str:
        return hashlib.sha256(f"{client_id}\0{secret}".encode()).hexdigest()

    def token(self, key: str, now: float) -> Optional[str]:
        with self._lock:
            hit = self._tokens.get(key)
            if hit and hit[0] - _REFRESH_MARGIN_SECONDS > now:
                self._tokens.move_to_end(key)
                return hit[1]
            return None

    def failed_recently(self, key: str, now: float) -> bool:
        with self._lock:
            until = self._failures.get(key)
            return until is not None and until > now

    def store_token(self, key: str, expires_at: float, token: str) -> None:
        with self._lock:
            self._tokens[key] = (expires_at, token)
            self._tokens.move_to_end(key)
            self._failures.pop(key, None)
            while len(self._tokens) > _CACHE_MAX_ENTRIES:
                self._tokens.popitem(last=False)

    def store_failure(self, key: str, now: float) -> None:
        with self._lock:
            self._failures[key] = now + _NEGATIVE_TTL_SECONDS
            self._failures.move_to_end(key)
            self._tokens.pop(key, None)
            while len(self._failures) > _CACHE_MAX_ENTRIES:
                self._failures.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._tokens.clear()
            self._failures.clear()


_cache = _TokenCache()


def clear_token_cache() -> None:
    """Drop every cached token and failure (tests, and after a revocation)."""
    _cache.clear()


def _request_token(client_id: str, secret: str) -> Optional[tuple[str, int]]:
    """Client-credentials request to Cognito. ``(token, expires_in)`` or None."""
    import httpx

    url = token_url()
    if not url:
        return None
    try:
        resp = httpx.post(
            url,
            data={"grant_type": "client_credentials", "scope": service_scope()},
            auth=(client_id, secret),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=_EXCHANGE_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as e:
        logger.warning("service client token exchange failed: %s", type(e).__name__)  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        return None
    if resp.status_code != 200:
        try:
            error_code = resp.json().get("error", "unknown")
        except (ValueError, AttributeError):
            error_code = "unparseable"
        logger.info(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            "service client token exchange refused: client=%s status=%s error=%s",
            client_id,
            resp.status_code,
            error_code,
        )
        return None
    try:
        body = resp.json()
        return body["access_token"], int(body.get("expires_in") or 3600)
    except (ValueError, KeyError, TypeError):
        logger.warning("service client token exchange returned an unexpected body")
        return None


def exchange_basic_credentials(value: str) -> Optional[str]:
    """Exchange a Basic value for a Cognito access token, using the cache.

    Returns None for malformed credentials, a client id that is not in the
    registry (Cognito is not called), or a refusal by Cognito. The returned token
    still goes through full verification by the caller.
    """
    parsed = parse_basic_credentials(value)
    if parsed is None:
        return None
    client_id, secret = parsed
    if get_registry().get(client_id) is None:
        logger.info("service client token exchange refused: unregistered client=%s", client_id)  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        return None

    key = _TokenCache.key(client_id, secret)
    now = time.time()
    cached = _cache.token(key, now)
    if cached:
        return cached
    if _cache.failed_recently(key, now):
        return None

    result = _request_token(client_id, secret)
    if result is None:
        _cache.store_failure(key, now)
        return None
    token, expires_in = result
    _cache.store_token(key, now + expires_in, token)
    return token
