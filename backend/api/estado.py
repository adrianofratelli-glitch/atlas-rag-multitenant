"""Status do Atlas e do grafo, com cache curto."""

from __future__ import annotations

import logging
import time
import threading

from backend.config import CLIENT_ID, DB_NAME
from backend import documents
from backend.db import get_client

logger = logging.getLogger("rag_poc")

# Real Atlas status (actual ping, with a short cache)
_status_lock = threading.Lock()
_status_cache = {"ts": 0.0, "online": False, "chunks": None}


def _ping_atlas():
    try:
        client = get_client()
        client.admin.command("ping")
        # estimated_document_count reads collection metadata — O(1) instead of a
        # full scan; exactness doesn't matter for a status badge.
        chunks = client[DB_NAME]["documents"].estimated_document_count()
        return True, chunks
    except Exception:
        logger.exception("Atlas ping failed")
        return False, None


def get_status(force: bool = False, max_age: float = 15):
    with _status_lock:
        now = time.time()
        if force or (now - _status_cache["ts"] > max_age):
            online, chunks = _ping_atlas()
            _status_cache.update(ts=now, online=online, chunks=chunks)
        return _status_cache["online"], _status_cache["chunks"]

_graph_status_lock = threading.Lock()
_graph_status_cache = {"ts": 0.0, "value": None}


def get_graph_status(force: bool = False) -> dict:
    """Metadados do último backend/build_graph.py (`_meta.graph_build`), com cache curto."""
    with _graph_status_lock:
        now = time.time()
        if not force and _graph_status_cache["value"] is not None and now - _graph_status_cache["ts"] < 30:
            return _graph_status_cache["value"]
        try:
            doc = get_client()[DB_NAME]["_meta"].find_one({"_id": "graph_build", "client_id": CLIENT_ID})
        except Exception:
            logger.exception("graph status lookup failed")
            doc = None
        value = {"ready": False} if not doc else {
            "ready": doc.get("entities", 0) > 0,
            "entities": doc.get("entities", 0), "relations": doc.get("relations", 0),
            "communities": doc.get("communities", 0), "chunks": doc.get("chunks", 0),
            "types": doc.get("types", {}),
            "built_at": documents.iso_utc(doc.get("built_at")) if doc.get("built_at") else None,
        }
        _graph_status_cache.update(ts=now, value=value)
        return value
