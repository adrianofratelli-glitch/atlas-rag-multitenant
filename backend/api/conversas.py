"""SSE, uso de tokens, nível de acesso concedido e histórico de conversas."""

from __future__ import annotations

import logging
import json

from fastapi import HTTPException

from backend import auth
from backend import observability
from backend.config import CLIENT_ID, CLIENT_NAME, DOCUMENT_TITLE, DB_NAME, FOLLOWUPS, DEFAULT_FOLLOWUPS
from backend.db import get_client

from . import concorrencia, escopo

logger = logging.getLogger("rag_poc")

def _get_followups(query: str):
    q = query.lower()
    for key, suggestions in FOLLOWUPS.items():
        if key in q:
            return [escopo._clean(s) for s in suggestions]
    return [escopo._clean(s) for s in DEFAULT_FOLLOWUPS]


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _track_usage(chunk_agg) -> None:
    """Surfaces Claude token spend (incl. cache hits) at /api/metrics."""
    if chunk_agg is None:
        return
    usage = getattr(chunk_agg, "usage_metadata", None) or {}
    observability.metrics.bump("anthropic_input_tokens", usage.get("input_tokens", 0))
    observability.metrics.bump("anthropic_output_tokens", usage.get("output_tokens", 0))
    details = usage.get("input_token_details") or {}
    observability.metrics.bump("anthropic_cache_read_tokens", details.get("cache_read", 0))
    observability.metrics.bump("anthropic_cache_write_tokens", details.get("cache_creation", 0))


# Access control: map an access profile to the allowed levels.
# Default-deny: only the exact value "restrito" unlocks restricted content —
# any other/unknown value falls back to public-only. The profile itself is decided
# server-side (`_granted_level`, backend/auth.py), never taken from the request body.
def _levels_for(access_level: str) -> list:
    return auth.levels_for(access_level)


def _granted_level(authorization: str | None) -> str:
    """Nível concedido pelo token da requisição; token inválido/expirado/de outro tenant -> 401."""
    try:
        return auth.granted_level(authorization, CLIENT_ID)
    except auth.AuthError as e:
        observability.metrics.bump("auth_rejected", 1)
        raise HTTPException(status_code=401, detail=f"token de acesso recusado: {e}",
                            headers={"WWW-Authenticate": "Bearer"})


# Conversation memory persisted in MongoDB (same platform as the vectors)
# Each conversation is stamped with the tenant and the access level it was produced
# under: reading it back requires the same tenant and at least that level (a public
# caller holding the thread_id of a restricted conversation gets 404, not the answers).
def _conversation_filter(thread_id):
    # `None` também casa documento legado sem o campo (banco do próprio tenant, `_meta` carimbado).
    return {"_id": thread_id, "client_id": {"$in": [CLIENT_ID, None]}}


def _save_conversation(thread_id, messages, access_level="publico"):
    if not thread_id:
        return
    from datetime import datetime, timezone
    try:
        col = get_client()[DB_NAME]["conversations"]
        prev = col.find_one(_conversation_filter(thread_id), {"access_level": 1})
        if prev is not None and not auth.can_read(access_level, prev.get("access_level")):
            # Thread produzida num nível acima do atual: não sobrescreve a conversa de outro perfil.
            logger.warning("conversation not saved: level below thread level thread_id=%s", thread_id)
            return
        col.update_one(
            _conversation_filter(thread_id),
            {"$set": {
                "client": CLIENT_NAME,
                "client_id": CLIENT_ID,
                "access_level": access_level,
                "document": DOCUMENT_TITLE,
                "messages": messages,
                "updated_at": datetime.now(timezone.utc),
            }},
            upsert=True,
        )
    except Exception:
        logger.exception("conversation persistence failed thread_id=%s", thread_id)  # must never break the chat


def _load_conversation(thread_id, granted="publico"):
    try:
        doc = get_client()[DB_NAME]["conversations"].find_one(_conversation_filter(thread_id))
        if not doc or not auth.can_read(granted, doc.get("access_level")):
            return []
        return [{"role": m.get("role"), "content": m.get("content")}
                for m in doc.get("messages", [])[-concorrencia.MAX_HISTORY_MESSAGES:]]
    except Exception:
        logger.exception("conversation load failed thread_id=%s", thread_id)
        return []
