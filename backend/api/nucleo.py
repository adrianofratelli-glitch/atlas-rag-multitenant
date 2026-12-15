"""App FastAPI: boot, CORS, middleware de observabilidade, /metrics e /health."""

from __future__ import annotations

import logging
import os
import re
import time
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from dotenv import load_dotenv

from backend import observability
from backend import telemetry
from backend.config import CLIENT_ID, DB_NAME
from backend import documents
from backend.db import verify_tenant_identity

from . import estado

logger = logging.getLogger("rag_poc")

load_dotenv()
observability.setup_logging()
logger = logging.getLogger("rag_poc")

app = FastAPI(title="RAG · MongoDB Atlas Vector Search (POC)", version="1.4.1")


@app.on_event("startup")
def _init_tracing_on_boot():
    telemetry.init()


@app.on_event("startup")
def _cleanup_uploads_on_boot():
    removed = documents.cleanup_upload_dir()
    if removed:
        logger.info("removed %d leftover upload file(s) from a previous process", removed)


@app.on_event("startup")
def _verify_tenant_on_boot():
    """Abort boot if MONGO_URI/DB_NAME point at a database stamped for a
    different tenant — catches a copy-pasted .env / swapped connection string
    before the app starts serving or ingesting against the wrong tenant."""
    verify_tenant_identity(DB_NAME, CLIENT_ID)

# CORS: restricted to known origins by default (the Vite dev server proxies
# /api -> :8180, so it never needs a cross-origin allowance in dev). Set
# ALLOWED_ORIGINS to a comma-separated list for other deployments.
_allowed_origins = [
    o.strip() for o in os.getenv(
        "ALLOWED_ORIGINS", "http://localhost:5180,http://127.0.0.1:5180"
    ).split(",") if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)


_MULTIPART_OVERHEAD = 64 * 1024
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def _safe_request_id(value: str | None) -> str:
    """Client-supplied X-Request-Id is echoed and logged: accept only a short token."""
    if value and _REQUEST_ID_RE.match(value):
        return value
    return uuid4().hex[:16]


@app.middleware("http")
async def _request_observability(request: Request, call_next):
    """request_id on every response + per-route latency/error counters at /api/metrics."""
    request_id = _safe_request_id(request.headers.get("x-request-id"))
    start = time.perf_counter()
    if request.method == "POST" and request.url.path == "/api/documents":
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > documents.MAX_UPLOAD_BYTES + _MULTIPART_OVERHEAD:
            observability.metrics.observe(request.url.path, 413, 0.0)
            return JSONResponse(
                {"detail": f"arquivo acima do limite de {documents.MAX_UPLOAD_BYTES // (1024 * 1024)} MB"},
                status_code=413, headers={"X-Request-Id": request_id})
    try:
        response = await call_next(request)
    except Exception:
        observability.metrics.observe(request.url.path, 500, (time.perf_counter() - start) * 1000)
        logger.exception("unhandled error request_id=%s path=%s", request_id, request.url.path)
        raise
    elapsed_ms = (time.perf_counter() - start) * 1000
    observability.metrics.observe(request.url.path, response.status_code, elapsed_ms)
    response.headers["X-Request-Id"] = request_id
    return response


@app.get("/api/metrics")
def api_metrics():
    """In-process counters: requests/errors/latency per route + business counters."""
    return observability.metrics.snapshot()


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics():
    return Response(observability.metrics.prometheus(), media_type="text/plain; version=0.0.4")


@app.get("/api/health")
def api_health():
    # Cache curto (3 s): o Portal e o balanceador sondam com timeout de ~0,8 s e um ping ao
    # Atlas em toda chamada (~0,5 s, 1,2 s na primeira) fazia o probe estourar e a PoV
    # aparecer como degradada logo depois de subir. Uma queda do Mongo ainda aparece em 3 s.
    online, chunks = estado.get_status(max_age=3)
    payload = {"status": "ready" if online else "degraded", "mongodb": online, "chunks": chunks}
    return JSONResponse(payload, status_code=200 if online else 503)


@app.get("/health/live")
def api_liveness():
    return {"status": "alive"}
