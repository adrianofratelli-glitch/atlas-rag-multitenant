"""Rotas /api/config, /api/session, /api/status e /api/history."""

from __future__ import annotations

import asyncio
import os
from uuid import UUID
from typing import Literal

from fastapi import Header, HTTPException
from pydantic import BaseModel, Field

from backend import auth
from backend import observability
from backend.config import CLIENT_ID, CLIENT_NAME, DOCUMENT_TITLE, DOCUMENT_DESCRIPTION, DB_NAME, NATIVE_ENABLED, QUESTIONS, GRAPH_QUESTIONS
from backend import documents

from . import conversas, escopo, estado, nucleo

# Endpoints
@nucleo.app.get("/api/config")
def api_config():
    return {
        "client_name": CLIENT_NAME,
        "document_title": DOCUMENT_TITLE,
        "document_description": DOCUMENT_DESCRIPTION,
        "db_name": DB_NAME,
        "questions": [escopo._clean(q) for q in QUESTIONS[:8]],
        "native": NATIVE_ENABLED,
        "embed_model": escopo.EMBED_MODEL,
        "embed_dim": escopo.EMBED_DIM,
        "rerank_model": escopo.RERANK_MODEL,
        "index": escopo.VECTOR_INDEX,
        "upload_enabled": True,
        "max_upload_mb": documents.MAX_UPLOAD_BYTES // (1024 * 1024),
        "upload_ttl_hours": documents.UPLOAD_TTL_HOURS,
        "supported_formats": sorted(documents.SUPPORTED_FORMATS),
        "graph": estado.get_graph_status() if NATIVE_ENABLED else {"ready": False},
        "graph_questions": [escopo._clean(q) for q in GRAPH_QUESTIONS[:8]],
        # O perfil de acesso é decidido no servidor (token); `demo_login` diz se esta instância
        # emite tokens de demonstração em /api/session (produção: RAG_DEMO_LOGIN=0 + IdP).
        "auth": {"demo_login": auth.DEMO_LOGIN, "levels": list(auth.LEVELS),
                 # Sem RAG_DEMO_PASSWORD o restrito sai sem senha; com ela, a UI pede a senha.
                 "restricted_requires_password": bool(auth.DEMO_PASSWORD),
                 "restricted_available": auth.DEMO_LOGIN},
    }


DEMO_FAIL_DELAY_S = max(0.0, float(os.getenv("RAG_DEMO_FAIL_DELAY_S", "1.0")))


class SessionBody(BaseModel):
    level: Literal["publico", "restrito"] = "publico"
    # Senha de demo (RAG_DEMO_PASSWORD) — exigida acima do público só quando a variável existe.
    password: str | None = Field(default=None, max_length=200)


@nucleo.app.post("/api/session")
async def api_session(body: SessionBody):
    """Emissor de demonstração: devolve um token assinado para o perfil pedido.

    Substitui o antigo `access_level` livre no corpo do chat: o chat passa a confiar só no
    token verificado. Em produção desligue (`RAG_DEMO_LOGIN=0`) e emita o token no IdP.
    """
    if not auth.DEMO_LOGIN:
        raise HTTPException(status_code=404, detail="emissor de demonstração desligado")
    if not auth.demo_can_issue(body.level, body.password):
        observability.metrics.bump("auth_demo_refused", 1)
        # Atraso fixo em toda falha: força bruta na senha fica lenta (assíncrono: não prende thread).
        await asyncio.sleep(DEMO_FAIL_DELAY_S)
        raise HTTPException(status_code=401, detail="perfil restrito exige a senha de demonstração")
    token = auth.issue_token(CLIENT_ID, body.level)
    observability.metrics.bump("auth_demo_tokens", 1)
    return {"token": token, "level": body.level, "expires_in": auth.TOKEN_TTL_S}


@nucleo.app.get("/api/session")
def api_whoami(authorization: str | None = Header(default=None)):
    level = conversas._granted_level(authorization)
    return {"level": level, "levels": conversas._levels_for(level)}


@nucleo.app.get("/api/status")
def api_status(force: bool = False):
    online, chunks = estado.get_status(force=force)
    return {"online": online, "chunks": chunks, "db_name": DB_NAME}


@nucleo.app.get("/api/history/{thread_id}")
def api_history(thread_id: UUID, authorization: str | None = Header(default=None)):
    """Resume a conversation persisted in MongoDB (same tenant, level >= the thread's)."""
    granted = conversas._granted_level(authorization)
    return {"thread_id": str(thread_id), "messages": conversas._load_conversation(str(thread_id), granted)}
