"""LLM via gateway, corpo do /api/chat e a rota de chat em streaming."""

from __future__ import annotations

import logging
import os
import queue
import threading
from functools import lru_cache
from uuid import UUID
from typing import Annotated, Literal

from fastapi import Header, HTTPException
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field, StringConstraints, model_validator
from langchain_anthropic import ChatAnthropic

from backend import auth
from backend import observability
from backend.llm_gateway import gateway_settings
from backend import rag_graph
from backend.resilience import friendly_error
from backend.config import CLIENT_ID, CLIENT_NAME, DOCUMENT_TITLE, NATIVE_ENABLED, SYSTEM_PROMPT_EXTRA
from backend.agent import MODEL
from backend import documents
from backend import privacidade

from . import concorrencia, conversas, escopo, estado, nucleo, prompts, sumario

logger = logging.getLogger("rag_poc")

@lru_cache(maxsize=1)
def _get_llm() -> ChatAnthropic:
    """Reuse the SDK HTTP pool instead of rebuilding it for every SSE request.

    Destination and key come from `llm_gateway.gateway_settings()`: the Grove gateway
    (validated by `pov-shared`) or an explicit ANTHROPIC_BASE_URL — never an implicit default.
    """
    gw = gateway_settings()
    return ChatAnthropic(
        model=MODEL,
        temperature=0,
        streaming=True,
        api_key=gw["api_key"],
        anthropic_api_url=gw["base_url"],
        default_headers=gw["headers"],
        timeout=float(os.getenv("ANTHROPIC_TIMEOUT_SECONDS", "45")),
        max_retries=int(os.getenv("ANTHROPIC_MAX_RETRIES", "2")),
        # 3000: enumerações (todas as ações de uma unidade) eram cortadas no meio da tabela com
        # 1500. Teto igual para os dois motores, ou o lado a lado deixaria um escrever o dobro.
        max_tokens=int(os.getenv("ANTHROPIC_MAX_TOKENS", "3000")),
    )

# Resilience is on by default; the variables only tune or switch it off:
#   LLM_STREAM_MAX_ATTEMPTS=N  -> retry Claude only before the first token (default 3; 1 = off)
#   STREAM_DEADLINE_S=N        -> total SSE generation budget in seconds (default 120; 0 = off)
# Opt-in (network/cost or behaviour change):
#   TRACE_SINK=console|phoenix|atlas  -> spans per RAG stage (TRACE_MASK_PII is forced to 1)
#   RAG_REFUSE_WEAK_EVIDENCE=1        -> explicit refusal when retrieval evidence is too weak (backend/agent.py)
LLM_STREAM_MAX_ATTEMPTS = max(1, int(os.getenv("LLM_STREAM_MAX_ATTEMPTS", "3")))
STREAM_DEADLINE_S = max(0.0, float(os.getenv("STREAM_DEADLINE_S", "120")))
REFUSAL_MESSAGE = (
    "Não encontrei no documento evidência suficiente para responder a essa pergunta com segurança. "
    "Reformule citando o tema, a seção ou o número da ação que você procura."
)


class ChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(..., min_length=1, max_length=12000)


class ChatBody(BaseModel):
    question: str = Field(..., min_length=1, max_length=concorrencia.MAX_QUESTION_LENGTH)
    messages: list[ChatMessage] = Field(default_factory=list, max_length=concorrencia.MAX_HISTORY_MESSAGES)
    thread_id: UUID | None = None
    # Pedido do cliente: só REDUZ o perfil concedido pelo token (ver backend/auth.py). Ausente = o do token.
    access_level: Literal["publico", "restrito"] | None = None
    # Empty/absent means "every indexed document"; otherwise retrieval is scoped
    # to these metadata.source values (the documents picked in the UI).
    sources: list[Annotated[str, StringConstraints(min_length=1, max_length=200)]] = Field(
        default_factory=list, max_length=50)
    # Workspace tab the question came from. "base" = the tenant's reference
    # corpus, "uploads" = content sent through the UI, "all" = no scoping.
    # Resolved server-side so an empty `sources` can never leak the other tab.
    scope: Literal["all", "base", "uploads"] = "all"
    # Motor de recuperação. "graph" percorre o grafo de conhecimento (kg_entities) do espaço:
    # o do corpus base (backend/build_graph.py; `sources` ignorado, o grafo é do corpus inteiro) ou os
    # dos uploads (montados no fim de cada upload; `sources` restringe como na busca híbrida).
    engine: Literal["hybrid", "graph"] = "hybrid"
    # Trechos finais no prompt (padrão 8). Existe para o eval comparar os motores com o mesmo
    # orçamento de contexto; a UI não envia. Teto baixo: cada trecho a mais é token pago.
    final_n: int | None = Field(default=None, ge=1, le=32)

    @model_validator(mode="after")
    def bound_history_size(self):
        if sum(len(message.content) for message in self.messages) > concorrencia.MAX_HISTORY_CHARS:
            raise ValueError("chat history exceeds the configured character budget")
        return self


@nucleo.app.post("/api/chat")
def api_chat(body: ChatBody, authorization: str | None = Header(default=None)):
    """SSE stream of {type: meta|token|done|error} events."""

    # O perfil vem do token verificado; `access_level` do corpo só pode reduzi-lo.
    access_level = auth.effective_level(conversas._granted_level(authorization), body.access_level)
    levels = conversas._levels_for(access_level)

    question = privacidade.mask(body.question.strip())
    if not question:
        raise HTTPException(status_code=422, detail="question must not be empty")
    if len(question) > concorrencia.MAX_QUESTION_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"question exceeds {concorrencia.MAX_QUESTION_LENGTH} characters",
        )
    graph_engine = body.engine == "graph"
    if graph_engine and not NATIVE_ENABLED:
        raise HTTPException(status_code=422, detail="o motor Graph-RAG exige RAG_NATIVE=1")
    if graph_engine and body.scope != "uploads":
        body = body.model_copy(update={"scope": "base", "sources": []})
    try:
        workspace_sources = documents.sources_for_scope(body.scope, levels)
    except Exception:
        logger.exception("workspace scope resolution failed scope=%s", body.scope)
        raise HTTPException(status_code=503, detail="não foi possível resolver o escopo do workspace")
    if workspace_sources is None:
        effective_sources = body.sources or None
    else:
        picked = [s for s in body.sources if s in workspace_sources]
        effective_sources = picked or workspace_sources
        if not effective_sources:
            # Empty workspace: answering here would fall back to the whole
            # tenant corpus, which is exactly the mixing the tabs prevent.
            def empty_gen():
                yield conversas._sse({"type": "meta", "stats": {"mode": "empty_workspace"},
                            "sources": [], "elapsed_ms": 0, "followups": []})
                yield conversas._sse({"type": "token", "delta":
                            "Este espaço ainda não tem conteúdo indexado. "
                            "Envie um documento na Base de conhecimento desta aba e pergunte de novo."})
                yield conversas._sse({"type": "done"})

            return StreamingResponse(empty_gen(), media_type="text/event-stream")
    if escopo._is_obviously_out_of_scope(question):
        reply = escopo._scope_reply()

        def scope_gen():
            yield conversas._sse({
                "type": "meta", "stats": {"mode": "scope_redirect"},
                "sources": [], "elapsed_ms": 0, "followups": conversas._get_followups(question),
            })
            yield conversas._sse({"type": "token", "delta": reply})
            yield conversas._sse({"type": "done"})

        return StreamingResponse(scope_gen(), media_type="text/event-stream")
    if not concorrencia._chat_slots.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="RAG concurrency limit reached; retry shortly")
    lease = concorrencia.SlotLease(concorrencia._chat_slots)
    turn = {"worker_started": False}
    client_gone = threading.Event()

    def gen():
        try:
            online, _ = estado.get_status()
            if not online:
                yield conversas._sse(
                    {
                        "type": "error",
                        "message": "Não foi possível conectar ao MongoDB Atlas. "
                        "Verifique se o cluster está ativo (não pausado) e se seu IP "
                        "está liberado na Access List, depois tente novamente.",
                    }
                )
                return
            # With a document picked in the UI, name it in the prompt instead of
            # the tenant's default title — the uploaded file is what's retrievable.
            # Naming every base chunk source would bloat the prompt; the tenant
            # title already describes that corpus. Uploads get named explicitly.
            named = effective_sources if (body.sources or body.scope == "uploads") else None
            scope_title = ", ".join(named) if named else DOCUMENT_TITLE
            static_instructions = prompts.SYSTEM_PROMPT_STATIC.format(
                document_title=scope_title, client_name=CLIENT_NAME,
                extra=SYSTEM_PROMPT_EXTRA + (prompts.GRAPH_PROMPT_EXTRA if graph_engine else ""),
            )
            outline = sumario._get_document_outline(levels, effective_sources)
            if outline:
                static_instructions = f"{static_instructions}\n\n{outline}"
            history = privacidade.mask_history([message.model_dump() for message in body.messages])

            # O grafo (backend/rag_graph.py) roda retrieve -> (refuse | generate) numa thread
            # própria e empurra cada evento SSE numa fila — o endpoint continua uma
            # função geradora síncrona (o driver Anthropic também é síncrono aqui),
            # então é assim que o streaming token a token sobrevive à migração para
            # o StateGraph em vez de virar uma resposta em lote.
            event_queue: queue.Queue = queue.Queue()
            _DONE = object()

            def _emit(event):
                if client_gone.is_set():
                    # Ninguém está lendo: interrompe a geração em vez de gastar tokens à toa.
                    raise concorrencia.ClientGone()
                event_queue.put(event)

            def _worker():
                try:
                    final_state = rag_graph.run_turn(
                        question=question, access_levels=levels,
                        sources=effective_sources, history=history,
                        static_instructions=static_instructions, llm=_get_llm(),
                        client_id=CLIENT_ID, model_name=MODEL,
                        max_attempts=LLM_STREAM_MAX_ATTEMPTS, stream_deadline_s=STREAM_DEADLINE_S,
                        refusal_message=REFUSAL_MESSAGE, followups=conversas._get_followups(question),
                        metrics=observability.metrics, track_usage=conversas._track_usage, emit=_emit,
                        thread_id=str(body.thread_id) if body.thread_id else None,
                        engine=body.engine, final_n=body.final_n,
                        graph_scope="uploads" if body.scope == "uploads" else "base",
                    )
                    event_queue.put(("_final", final_state))
                except Exception as exc:  # noqa: BLE001 — repassa pro consumidor, não derruba a thread
                    event_queue.put(("_error", exc))
                finally:
                    lease.release()  # a geração terminou: libera mesmo que o cliente já tenha ido embora
                    event_queue.put(_DONE)

            worker = threading.Thread(target=_worker, daemon=True)
            turn["worker_started"] = True
            worker.start()
            final_state = {}
            worker_error = None
            while True:
                item = event_queue.get()
                if item is _DONE:
                    break
                if isinstance(item, tuple) and item[0] == "_final":
                    final_state = item[1]
                    continue
                if isinstance(item, tuple) and item[0] == "_error":
                    worker_error = item[1]
                    continue
                yield conversas._sse(item)
            worker.join()
            if worker_error is not None:
                raise worker_error
            if final_state.get("refused") or final_state.get("timed_out"):
                return

            # Persist the conversation in MongoDB (same platform as the vectors)
            conversas._save_conversation(
                str(body.thread_id) if body.thread_id else None,
                history + [{"role": "user", "content": question},
                           {"role": "assistant", "content": final_state.get("full_response", "")}],
                access_level,
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("chat turn failed thread_id=%s", body.thread_id)
            yield conversas._sse(
                {
                    "type": "error",
                    "message": friendly_error(e),
                }
            )
        finally:
            if not turn["worker_started"]:
                lease.release()

    def _on_response_end():
        # Roda quando a resposta termina, inclusive por desconexão do cliente: interrompe a geração
        # e, se o gerador nem começou (o `finally` dele ainda não existe), devolve o slot.
        client_gone.set()
        if not turn["worker_started"]:
            lease.release()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             background=BackgroundTask(_on_response_end))
