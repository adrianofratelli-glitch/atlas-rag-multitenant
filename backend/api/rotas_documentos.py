"""Rotas /api/documents*: listagem, upload, job e remoção."""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import File, Form, Header, HTTPException, UploadFile

from backend import auth
from backend import observability
from backend import documents

from . import conversas, nucleo

logger = logging.getLogger("rag_poc")

# Document library: list, upload (queued ingestion), poll a job, delete
@nucleo.app.get("/api/documents")
def api_documents(authorization: str | None = Header(default=None)):
    """Every document indexed in the tenant DB + the currently known jobs.

    `truncated`/`total` let the UI warn when the tenant has more documents
    than the listing shows (see documents.DOCUMENTS_LIST_LIMIT).
    """
    levels = conversas._levels_for(conversas._granted_level(authorization))
    try:
        listing = documents.list_documents(levels)
    except Exception:
        logger.exception("document listing failed")
        raise HTTPException(status_code=503, detail="não foi possível listar os documentos")
    return {
        "documents": listing["documents"],
        "truncated": listing["truncated"],
        "total": listing["total"],
        # Job de upload restrito leva source/filename: só aparece para quem lê o nível.
        "jobs": [j for j in documents.list_jobs() if j.get("nivel_acesso", "restrito") in levels],
    }


@nucleo.app.post("/api/documents")
async def api_upload_document(
    file: UploadFile = File(...),
    nivel_acesso: Literal["publico", "restrito"] = Form("publico"),
    reset: bool = Form(False),
    authorization: str | None = Header(default=None),
):
    """Accept a document and queue it for the same pipeline the CLI runs.

    Returns immediately with a job; the UI polls /api/documents/jobs/{job_id}.
    Embedding is rate-limited upstream, so a large file takes minutes.
    """
    # Read at most limit+1 bytes: an oversized upload is rejected without loading it whole
    # into memory (the Content-Length guard in the middleware stops most of them earlier).
    granted = conversas._granted_level(authorization)
    if nivel_acesso not in conversas._levels_for(granted):
        # Gravar conteúdo restrito exige o mesmo perfil que lê-lo.
        raise HTTPException(status_code=403, detail="enviar documento restrito exige perfil restrito")
    content = await file.read(documents.MAX_UPLOAD_BYTES + 1)
    try:
        job = documents.start_ingestion(
            file.filename or "", content, nivel_acesso=nivel_acesso, reset=reset,
            granted_level=granted,
        )
    except documents.SourceNotAccessibleError as e:
        # Mesmo 404 com ou sem reset: não sobrescreve nem confirma o documento de outro nível.
        raise HTTPException(status_code=404, detail=str(e))
    except documents.UploadError as e:
        raise HTTPException(status_code=422, detail=str(e))
    observability.metrics.bump("documents_uploaded", 1)
    return job


@nucleo.app.get("/api/documents/jobs/{job_id}")
def api_document_job(job_id: str, authorization: str | None = Header(default=None)):
    levels = conversas._levels_for(conversas._granted_level(authorization))
    job = documents.get_job(job_id)
    # Inexistente e sem permissão respondem igual: o job restrito não se revela.
    if not job or job.get("nivel_acesso", "restrito") not in levels:
        raise HTTPException(status_code=404, detail="job não encontrado")
    return job


@nucleo.app.delete("/api/documents/{source}")
def api_delete_document(source: str, authorization: str | None = Header(default=None)):
    """Remove every chunk of one uploaded document — demo cleanup.

    The tenant's reference corpus is refused: it is what the whole demo reads
    from, and re-ingesting it costs an hour of rate-limited embedding calls.
    Removing requires a grant that covers every chunk of the document; a document
    the caller cannot read answers 404, exactly like one that does not exist.
    """
    granted = conversas._granted_level(authorization)
    try:
        doc_levels = documents.source_levels(source)
    except Exception:
        logger.exception("document level lookup failed source=%s", source)
        raise HTTPException(status_code=503, detail="não foi possível remover o documento")
    if not doc_levels or not auth.can_read(granted, auth.max_level(doc_levels)):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    try:
        deleted = documents.delete_document(source, conversas._levels_for(granted))
    except documents.ProtectedDocumentError:
        raise HTTPException(
            status_code=403,
            detail="documento base do tenant — protegido contra remoção",
        )
    except Exception:
        logger.exception("document deletion failed source=%s", source)
        raise HTTPException(status_code=503, detail="não foi possível remover o documento")
    if deleted == 0:
        raise HTTPException(status_code=404, detail="documento não encontrado")
    return {"source": source, "deleted_chunks": deleted}
