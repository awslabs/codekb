"""Service-client management (administrators only).

Endpoints under /api/service-clients. Every management call requires a signed-in
person in the ``CODEKB_ADMIN_GROUP`` Cognito group. A client id in the path is
looked up in the registry first, so only clients created here can be changed or
deleted; the user-facing app clients of the pool are out of reach.

The client secret is returned once, by the create call, and never again.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ...core.logging_utils import get_logger
from ...service.codekb_service import CodeKBService
from ...serviceclients import is_enabled, mcp_url, service_scope, token_url
from ...serviceclients.cognito import CognitoClientAdmin, basic_credentials
from ...serviceclients.registry import get_registry, is_valid_client_id
from ..auth import is_admin, require_admin, require_current_user

logger = get_logger(__name__)

router = APIRouter()

MAX_HYPERSPACES = 50
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")


class CreateServiceClientRequest(BaseModel):
    name: str = Field(..., description="Display name, e.g. the calling system")
    hyperspace_ids: list[str] = Field(..., description="Hyperspaces the client may read")


class UpdateServiceClientRequest(BaseModel):
    hyperspace_ids: list[str] = Field(..., description="Replacement list of hyperspaces")


def _admin_client() -> CognitoClientAdmin:
    return CognitoClientAdmin()


def _require_enabled() -> None:
    if not is_enabled():
        raise HTTPException(status_code=404, detail="Service clients are not enabled.")


def _validate_name(name: str) -> str:
    name = (name or "").strip()
    if not _NAME_RE.match(name):
        raise HTTPException(
            status_code=400,
            detail=(
                "Name must be 1-64 characters: letters, digits, spaces, '.', '_' or '-', "
                "starting with a letter or digit."
            ),
        )
    return name


def _validate_hyperspaces(hyperspace_ids: list[str]) -> list[str]:
    """Deduplicate and require each hyperspace to exist (authoritative lookup)."""
    ids = list(dict.fromkeys(h.strip() for h in hyperspace_ids if isinstance(h, str) and h.strip()))
    if not ids:
        raise HTTPException(status_code=400, detail="Select at least one hyperspace.")
    if len(ids) > MAX_HYPERSPACES:
        raise HTTPException(status_code=400, detail=f"At most {MAX_HYPERSPACES} hyperspaces.")
    service = CodeKBService.instance()
    missing = [h for h in ids if service.read_hyperspace_config(h) is None]
    if missing:
        raise HTTPException(status_code=400, detail=f"Unknown hyperspace(s): {', '.join(missing)}")
    return ids


def _registered(client_id: str) -> dict:
    """The registry record for a client id from the path, or 404."""
    record = get_registry().get(client_id, fresh=True) if is_valid_client_id(client_id) else None
    if record is None:
        raise HTTPException(status_code=404, detail="Service client not found.")
    return record


def _public(record: dict) -> dict:
    return {
        "client_id": record["client_id"],
        "name": record.get("name"),
        "hyperspace_ids": record.get("hyperspace_ids") or [],
        "created_at": record.get("created_at"),
        "created_by": record.get("created_by"),
        "updated_at": record.get("updated_at"),
        "updated_by": record.get("updated_by"),
    }


@router.get("/capabilities")
async def capabilities(request: Request) -> dict:
    """Whether the feature is on and the caller may manage it (drives the UI)."""
    user = require_current_user(request)
    enabled = is_enabled()
    return {"enabled": enabled, "is_admin": enabled and is_admin(user)}


@router.get("")
async def list_service_clients(request: Request) -> list[dict]:
    _require_enabled()
    require_admin(request)
    records = await asyncio.to_thread(get_registry().list)
    return [_public(r) for r in records]


@router.post("", status_code=201)
async def create_service_client(
    body: CreateServiceClientRequest, request: Request, response: Response
) -> dict:
    _require_enabled()
    user = require_admin(request)
    name = _validate_name(body.name)
    hyperspace_ids = await asyncio.to_thread(_validate_hyperspaces, body.hyperspace_ids)

    admin = _admin_client()
    client_id, secret = await asyncio.to_thread(admin.create, name)
    record = {
        "client_id": client_id,
        "name": name,
        "hyperspace_ids": hyperspace_ids,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "created_by": user.email,
        "created_by_sub": user.sub,
    }
    try:
        await asyncio.to_thread(get_registry().put, record)
    except Exception:
        # Without a registry entry the client could never be used or managed
        # here: remove it from Cognito rather than leave an orphan.
        await asyncio.to_thread(admin.delete, client_id)
        raise
    logger.info(
        "audit service_client.create client=%s name=%s hyperspaces=%s by=%s",
        client_id,
        name,
        ",".join(hyperspace_ids),
        user.sub,
    )
    # The secret is in this response only: keep it out of every cache.
    response.headers["Cache-Control"] = "no-store"
    return {
        **_public(record),
        "client_secret": secret,
        "basic_credentials": basic_credentials(client_id, secret),
        "scope": service_scope(),
        "token_url": token_url(),
        "mcp_url": mcp_url(),
    }


@router.put("/{client_id}")
async def update_service_client(
    client_id: str, body: UpdateServiceClientRequest, request: Request
) -> dict:
    _require_enabled()
    user = require_admin(request)
    record = await asyncio.to_thread(_registered, client_id)
    hyperspace_ids = await asyncio.to_thread(_validate_hyperspaces, body.hyperspace_ids)
    record = {
        **record,
        "hyperspace_ids": hyperspace_ids,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "updated_by": user.email,
    }
    await asyncio.to_thread(get_registry().put, record)
    logger.info(
        "audit service_client.update client=%s hyperspaces=%s by=%s",
        client_id,
        ",".join(hyperspace_ids),
        user.sub,
    )
    return _public(record)


@router.delete("/{client_id}", status_code=204)
async def delete_service_client(client_id: str, request: Request) -> Response:
    _require_enabled()
    user = require_admin(request)
    await asyncio.to_thread(_registered, client_id)
    # Registry first: the client loses access as soon as the entry is gone,
    # even if the Cognito call below fails.
    await asyncio.to_thread(get_registry().delete, client_id)
    await asyncio.to_thread(_admin_client().delete, client_id)
    logger.info("audit service_client.delete client=%s by=%s", client_id, user.sub)
    return Response(status_code=204)
