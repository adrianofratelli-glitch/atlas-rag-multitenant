"""Latência do chat pela API de verdade: primeiro token e total, por motor.

    python -m eval.latency [--n 8] [--engine hybrid|graph] [--out eval/reports/latency.json]

Sobe o backend neste processo, em porta livre, com os checkpoints em memória; sem `thread_id` a API também não
salva a conversa. Lê o banco do `.env` e chama o LLM pelo gateway: uma pergunta por vez, para medir o turno e não
a fila. O relatório leva só tempos, sem pergunta nem resposta.
"""
import argparse
import json
import os
import socket
import statistics
import sys
import threading
import time
from pathlib import Path

import requests
import uvicorn

ROOT = Path(__file__).resolve().parents[1]


# Respostas prontas: chegam como token e done, mas nenhum modelo gerou nada.
NOT_GENERATED = {"refused_no_evidence", "scope_redirect", "empty_workspace"}


def start_api() -> str:
    os.environ["TRACE_SINK"] = "off"  # o sink do Atlas criaria índice e gravaria spans
    from langgraph.checkpoint.memory import MemorySaver

    from backend import documents, rag_graph
    from backend.config import CLIENT_ID, DB_NAME
    from backend.db import get_client

    def only_check_tenant(*_a, **_k):  # a do boot carimba o banco quando falta o carimbo
        if not get_client()[DB_NAME]["_meta"].find_one({"_id": "tenant_identity", "client_id": CLIENT_ID}):
            raise RuntimeError("banco sem carimbo deste tenant: suba o backend uma vez antes de medir")

    only_check_tenant()
    documents.cleanup_upload_dir = lambda *_a, **_k: []  # nem apagar upload de um backend aberto ao lado
    rag_graph.MongoDBSaver = lambda *_a, **_k: MemorySaver()  # medir não pode gravar no banco da demo
    from backend.api import app, nucleo
    nucleo.verify_tenant_identity = only_check_tenant
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    api = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            if requests.get(f"{api}/api/health", timeout=5).ok:
                return api
        except requests.RequestException:
            pass
        time.sleep(0.5)
    raise RuntimeError("backend não respondeu ao health em 60 s")


def turn(api: str, question: str, engine: str) -> dict:
    t0, out = time.perf_counter(), {"retrieval_ms": None, "ttft_ms": None, "total_ms": None, "error": None}
    done = False

    def ms() -> int:
        return int((time.perf_counter() - t0) * 1000)

    body = {"question": question, "messages": [], "scope": "base", "engine": engine, "access_level": "publico"}
    try:
        with requests.post(f"{api}/api/chat", json=body, stream=True, timeout=120) as resp:
            resp.raise_for_status()
            for line in resp.iter_lines(decode_unicode=True):
                if not line or not line.startswith("data:"):
                    continue
                event = json.loads(line[5:])
                kind = event["type"]
                if kind == "meta":
                    out["retrieval_ms"] = ms()
                    if (mode := (event.get("stats") or {}).get("mode")) in NOT_GENERATED:
                        out["error"] = f"sem geração: {mode}"
                elif kind == "token" and out["ttft_ms"] is None:
                    out["ttft_ms"] = ms()
                elif kind == "error":
                    out["error"] = "turno terminou em erro"
                elif kind == "done":
                    done = True
    except requests.RequestException as exc:
        out["error"] = f"transporte: {type(exc).__name__}"
    if not done and not out["error"]:
        out["error"] = "stream interrompido"
    out["total_ms"] = ms()
    return out


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if not r["error"] and r["ttft_ms"] is not None]
    res = {"turns": len(rows), "errors": len(rows) - len(ok)}
    for k in ("retrieval_ms", "ttft_ms", "total_ms"):
        values = [r[k] for r in ok if r[k] is not None]
        if values:
            res[k.replace("_ms", "_p50_ms")] = int(statistics.median(values))
            res[k.replace("_ms", "_max_ms")] = max(values)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--engine", default="hybrid", choices=("hybrid", "graph"))
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    data = json.loads((ROOT / "eval" / "questions.json").read_text(encoding="utf-8"))["answerable"]
    questions = [q["question"] if isinstance(q, dict) else q for q in data][: a.n + 1]
    if len(questions) <= a.n:
        ap.error(f"questions.json tem {len(data)} pergunta(s); --n precisa ser menor")
    api = start_api()
    turn(api, questions[-1], a.engine)  # aquece conexões e caches; fora da conta
    rows = []
    for q in questions[: a.n]:
        rows.append(turn(api, q, a.engine))
        print(json.dumps(rows[-1]), flush=True)
    report = {"engine": a.engine, "summary": summarize(rows), "rows": rows}
    print(json.dumps(report["summary"]))
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 1 if report["summary"]["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
