"""Service-client registry: one JSON object per client in the KB bucket.

``service-clients/{client_id}.json`` holds the client's name, the hyperspaces it
may read and who created it. No secret is ever stored here: the client secret
lives only in Cognito.

The registry is the authority for whether a client may call CodeKB at all: a
token for a client that is not registered is refused, even when Cognito signed
it. Reads on the authentication path are cached briefly per process, so a
revoked client stops working within ``CACHE_TTL_SECONDS`` on every task.
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Optional

from ..core.logging_utils import get_logger

logger = get_logger(__name__)

PREFIX = "service-clients/"
CACHE_TTL_SECONDS = 30

# Cognito app client ids are 1-128 word characters. Anything else is never a
# registry key, so it is rejected before it can reach an S3 key.
_CLIENT_ID_RE = re.compile(r"^[\w+]{1,128}$")


def is_valid_client_id(client_id: Any) -> bool:
    return isinstance(client_id, str) and bool(_CLIENT_ID_RE.match(client_id))


class ServiceClientRegistry:
    """S3-backed registry with a short per-process read cache."""

    def __init__(self, kb_manager: Any = None) -> None:
        if kb_manager is None:
            from ..persistence.knowledge_base_manager import KnowledgeBaseManager

            kb_manager = KnowledgeBaseManager()
        self.kb_manager = kb_manager
        self._cache: dict[str, tuple[float, Optional[dict]]] = {}
        self._lock = threading.Lock()

    # ── S3 helpers ──────────────────────────────────────────────────────

    def _key(self, client_id: str) -> str:
        if not is_valid_client_id(client_id):
            raise ValueError("Invalid client id")
        return f"{PREFIX}{client_id}.json"

    def _bucket(self) -> str:
        return self.kb_manager._get_s3_bucket()

    def _read(self, client_id: str) -> Optional[dict]:
        s3 = self.kb_manager.s3_client
        try:
            resp = s3.get_object(Bucket=self._bucket(), Key=self._key(client_id))
        except s3.exceptions.NoSuchKey:
            return None
        return json.loads(resp["Body"].read())

    # ── reads ───────────────────────────────────────────────────────────

    def get(self, client_id: str, *, fresh: bool = False) -> Optional[dict]:
        """The client's record, or None. Cached for ``CACHE_TTL_SECONDS``."""
        if not is_valid_client_id(client_id):
            return None
        now = time.monotonic()
        if not fresh:
            with self._lock:
                hit = self._cache.get(client_id)
            if hit and hit[0] > now:
                return hit[1]
        record = self._read(client_id)
        with self._lock:
            self._cache[client_id] = (now + CACHE_TTL_SECONDS, record)
        return record

    def list(self) -> list[dict]:
        """Every registered client, newest first. Always read from S3."""
        s3 = self.kb_manager.s3_client
        records: list[dict] = []
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket(), Prefix=PREFIX):
            for obj in page.get("Contents", []) or []:
                key = obj["Key"]
                if not key.endswith(".json"):
                    continue
                client_id = key[len(PREFIX) : -len(".json")]
                if not is_valid_client_id(client_id):
                    continue
                record = self._read(client_id)
                if record:
                    records.append(record)
        records.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return records

    # ── writes ──────────────────────────────────────────────────────────

    def put(self, record: dict) -> None:
        client_id = record["client_id"]
        self.kb_manager.s3_client.put_object(
            Bucket=self._bucket(),
            Key=self._key(client_id),
            Body=json.dumps(record).encode("utf-8"),
            ContentType="application/json",
        )
        with self._lock:
            self._cache[client_id] = (time.monotonic() + CACHE_TTL_SECONDS, record)

    def delete(self, client_id: str) -> None:
        self.kb_manager.s3_client.delete_object(Bucket=self._bucket(), Key=self._key(client_id))
        with self._lock:
            self._cache[client_id] = (time.monotonic() + CACHE_TTL_SECONDS, None)


_registry: Optional[ServiceClientRegistry] = None
_registry_lock = threading.Lock()


def get_registry() -> ServiceClientRegistry:
    """Process-wide registry, so the read cache is shared by every request."""
    global _registry
    with _registry_lock:
        if _registry is None:
            _registry = ServiceClientRegistry()
        return _registry


def set_registry(registry: Optional[ServiceClientRegistry]) -> None:
    """Replace the process-wide registry (tests)."""
    global _registry
    with _registry_lock:
        _registry = registry
