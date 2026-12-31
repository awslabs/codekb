"""Service clients: machine identities that read CodeKB over MCP.

A service client is a Cognito app client that uses the OAuth 2.0
client-credentials grant, plus a CodeKB registry entry (in the knowledge-base
bucket) that names it and lists the hyperspaces it may read. Administrators
(members of the ``CODEKB_ADMIN_GROUP`` Cognito group) manage them from the
Service clients page.

How a client calls CodeKB:

* ``Authorization: Bearer <access token>`` — a token it obtained itself from the
  Cognito token endpoint (for example through an AgentCore Gateway target).
* ``Authorization: Basic base64(client_id:client_secret)`` — CodeKB exchanges the
  pair for a token at the Cognito token endpoint and caches it until shortly
  before it expires. For callers that can only send fixed headers.

Either way the token is verified like any other (signature, issuer, expiry,
``token_use``), must carry the service scope, and must belong to a client that is
in the registry. Service clients are read-only and MCP-only, and see only the
public spaces that are members of their hyperspaces. They require
``CODEKB_REQUIRE_AUTHORIZATION`` to be on; with it off they are refused.
"""

from __future__ import annotations

import os
from typing import Optional


def service_scope() -> str:
    """The OAuth scope a service client's token must carry, or ``""``."""
    return (os.environ.get("CODEKB_SERVICE_CLIENT_SCOPE") or "").strip()


def admin_group() -> str:
    """Cognito group whose members manage service clients, or ``""``."""
    return (os.environ.get("CODEKB_ADMIN_GROUP") or "").strip()


def user_pool_id() -> Optional[str]:
    return (os.environ.get("CODEKB_COGNITO_USER_POOL_ID") or "").strip() or None


def cognito_region() -> str:
    return (
        os.environ.get("CODEKB_COGNITO_REGION")
        or os.environ.get("CODEKB_S3_REGION")
        or "us-east-1"
    )


def token_url() -> Optional[str]:
    """The Cognito OAuth token endpoint, from the hosted-UI domain."""
    domain = (os.environ.get("CODEKB_COGNITO_DOMAIN_URL") or "").strip().rstrip("/")
    return f"{domain}/oauth2/token" if domain else None


def mcp_url() -> Optional[str]:
    """The public MCP endpoint, for the connection details shown on creation."""
    domain = (os.environ.get("CODEKB_PUBLIC_DOMAIN") or "").strip()
    return f"https://{domain}/mcp/mcp" if domain else None


def is_enabled() -> bool:
    """True when every setting service clients depend on is present."""
    return bool(service_scope() and user_pool_id() and token_url())
