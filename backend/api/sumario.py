"""Sumário do corpus por tenant + ACL + fontes, com cache invalidado na mudança de corpus."""

from __future__ import annotations

import logging
import os
import time
import threading

from backend.config import CLIENT_ID, DB_NAME
from backend.agent import INJECTION_FILTER
from backend import documents
from backend.db import get_client

from . import concorrencia

logger = logging.getLogger("rag_poc")

# Document outline (TOC) appended to the cached system block. Anthropic only
# caches prefixes >= 1024 tokens; the instructions alone (~120 tokens) never
# reach that, so the cache_control marker would be a no-op. The outline —
# first-chunk preview of every page — is stable between requests (changes only
# on re-ingestion), pushes the block well past the minimum, and doubles as a
# map that helps the model cite the right pages.
_outline_lock = threading.Lock()
# key: (CLIENT_ID, corpus_version, access_levels tuple, selected sources tuple) -> {"ts", "text"}
# The outline goes into the prompt next to the retrieved chunks, so it must pass
# the SAME filter as retrieval: tenant (metadata.client_id), ACL and the selected
# sources. Every one of those is part of the key too, so the cache can never hand
# one caller's outline to another. Before 2026-10-08 the $match had no client_id:
# a chunk of another tenant sharing the collection (and a source name) reached
# the system prompt, and the cache kept it after the chunk was deleted.
_outline_cache: dict[tuple, dict] = {}
# Short TTL on top of corpus_version: deletes that bypass the API (TTL sweep of
# expired uploads, a script, another process) cannot bump corpus_version, so a
# stale preview must not outlive them by long. Rebuilding is one aggregation and
# yields the same text, so the Anthropic prompt cache still hits.
_OUTLINE_TTL_S = float(os.getenv("OUTLINE_CACHE_TTL_S", "60"))
_OUTLINE_CACHE_MAX = 16
OUTLINE_HEADER = (
    "SUMÁRIO DOS DOCUMENTOS (mapa de páginas, filtrado pelo mesmo tenant, perfil de acesso "
    "e documentos da busca; não é evidência: responda e cite somente o CONTEXTO):"
)


def invalidate_outline_cache() -> None:
    """Drop every cached outline. Registered as a corpus-change hook in backend.documents."""
    with _outline_lock:
        _outline_cache.clear()


documents.register_corpus_change_hook(invalidate_outline_cache)


def _outline_match(access_levels: list, sources: list | None) -> dict:
    """Same pre-filter as retrieval (agent/native_retrieval): tenant + ACL (+ sources)."""
    conditions = [
        {"metadata.client_id": CLIENT_ID},
        {"metadata.nivel_acesso": {"$in": list(access_levels)}},
    ]
    if sources:
        conditions.append({"metadata.source": {"$in": list(sources)}})
    return {"$and": conditions}


def _outline_line_is_safe(line: str) -> bool:
    """Same injection heuristic applied to retrieved chunks (fail-open without pov-shared)."""
    try:
        from guardrails import check_injection
    except ImportError:
        return True
    try:
        return check_injection(line, use_llm=False).ok
    except Exception:  # noqa: BLE001 — a broken heuristic must not drop the turn
        logger.exception("injection check on outline failed")
        return True


def _get_document_outline(access_levels: list, sources: list | None = None) -> str:
    key = (CLIENT_ID, documents.corpus_version, tuple(sorted(access_levels)), tuple(sorted(sources or [])))
    with _outline_lock:
        entry = _outline_cache.get(key)
        now = time.time()
        if entry and now - entry["ts"] < _OUTLINE_TTL_S and entry["text"]:
            return entry["text"]
        try:
            rows = get_client()[DB_NAME]["documents"].aggregate([
                {"$match": _outline_match(access_levels, sources)},
                {"$sort": {"metadata.page": 1, "metadata.chunk_id": 1}},
                {"$group": {
                    "_id": {"source": "$metadata.source", "page": "$metadata.page"},
                    "preview": {"$first": "$text"},
                }},
                {"$sort": {"_id.source": 1, "_id.page": 1}},
                {"$limit": 200},
            ])
            lines = [
                f"{r['_id']['source']} p.{r['_id']['page']}: {' '.join(r['preview'].split())[:160]}"
                for r in rows
            ]
            if INJECTION_FILTER:
                lines = [line for line in lines if _outline_line_is_safe(line)]
            text = OUTLINE_HEADER + "\n" + "\n".join(lines) if lines else ""
            text = text[:concorrencia.MAX_OUTLINE_CHARS]
        except Exception:
            logger.exception("document outline build failed — caching disabled this turn")
            text = ""
        # Drop stale corpus versions instead of growing without bound.
        if len(_outline_cache) >= _OUTLINE_CACHE_MAX:
            _outline_cache.clear()
        _outline_cache[key] = {"ts": now, "text": text}
        return text
