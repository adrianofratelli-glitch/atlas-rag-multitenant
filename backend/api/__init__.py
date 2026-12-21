"""
FastAPI backend for the RAG proof of concept on MongoDB Atlas Vector Search.

Exposes the RAG pipeline (vector search + re-ranking + generation with Claude)
to the React + LeafyGreen frontend over HTTP/SSE.

Reuses:
  - agent.retrieve_context(query) -> (context, sources, stats)
  - config (CLIENT_NAME, DOCUMENT_TITLE, ..., QUESTIONS, FOLLOWUPS)

Run:  uvicorn backend.api:app --reload --port 8180  (from the project root)
"""

from __future__ import annotations

import sys
import types

# Ordem de import = ordem de registro das rotas (e do OpenAPI).
from . import nucleo, concorrencia, escopo, estado, prompts, sumario, conversas, rotas_sessao, rotas_documentos, chat  # noqa: F401

# Nome de topo -> submódulo dono. Leitura de `api.X` resolve no dono (sempre o valor atual);
# troca (monkeypatch) tem de ser feita no dono, senão não vale para quem chama.
_DONO = {
    **dict.fromkeys(('_MULTIPART_OVERHEAD', '_REQUEST_ID_RE', '_allowed_origins', '_cleanup_uploads_on_boot', '_init_tracing_on_boot', '_request_observability', '_safe_request_id', '_verify_tenant_on_boot', 'api_health', 'api_liveness', 'api_metrics', 'app', 'prometheus_metrics'), 'nucleo'),
    **dict.fromkeys(('ClientGone', 'MAX_HISTORY_CHARS', 'MAX_HISTORY_MESSAGES', 'MAX_OUTLINE_CHARS', 'MAX_QUESTION_LENGTH', 'SlotLease', '_chat_slots'), 'concorrencia'),
    **dict.fromkeys(('EMBED_DIM', 'EMBED_MODEL', 'RERANK_MODEL', 'VECTOR_INDEX', '_EMOJI_RE', '_OUT_OF_SCOPE_PATTERNS', '_clean', '_is_obviously_out_of_scope', '_scope_reply'), 'escopo'),
    **dict.fromkeys(('_graph_status_cache', '_graph_status_lock', '_ping_atlas', '_status_cache', '_status_lock', 'get_graph_status', 'get_status'), 'estado'),
    **dict.fromkeys(('GRAPH_PROMPT_EXTRA', 'SYSTEM_PROMPT', 'SYSTEM_PROMPT_STATIC'), 'prompts'),
    **dict.fromkeys(('OUTLINE_HEADER', '_OUTLINE_CACHE_MAX', '_OUTLINE_TTL_S', '_get_document_outline', '_outline_cache', '_outline_line_is_safe', '_outline_lock', '_outline_match', 'invalidate_outline_cache'), 'sumario'),
    **dict.fromkeys(('_conversation_filter', '_get_followups', '_granted_level', '_levels_for', '_load_conversation', '_save_conversation', '_sse', '_track_usage'), 'conversas'),
    **dict.fromkeys(('DEMO_FAIL_DELAY_S', 'SessionBody', 'api_config', 'api_history', 'api_session', 'api_status', 'api_whoami'), 'rotas_sessao'),
    **dict.fromkeys(('api_delete_document', 'api_document_job', 'api_documents', 'api_upload_document'), 'rotas_documentos'),
    **dict.fromkeys(('ChatBody', 'ChatMessage', 'LLM_STREAM_MAX_ATTEMPTS', 'REFUSAL_MESSAGE', 'STREAM_DEADLINE_S', '_get_llm', 'api_chat'), 'chat'),
}

# Nome importado -> submódulos que o usam. Leitura no pacote devolve o do primeiro; troca no pacote
# não alcançaria nenhum deles, então é recusada: troque em cada submódulo (ou no módulo de origem).
_IMPORTADOS = {
    'Annotated': ('chat',),
    'BackgroundTask': ('chat',),
    'BaseModel': ('chat', 'rotas_sessao'),
    'BoundedSemaphore': ('concorrencia',),
    'CLIENT_ID': ('chat', 'conversas', 'estado', 'nucleo', 'rotas_sessao', 'sumario'),
    'CLIENT_NAME': ('chat', 'conversas', 'rotas_sessao'),
    'CORSMiddleware': ('nucleo',),
    'ChatAnthropic': ('chat',),
    'DB_NAME': ('conversas', 'estado', 'nucleo', 'rotas_sessao', 'sumario'),
    'DEFAULT_FOLLOWUPS': ('conversas',),
    'DOCUMENT_DESCRIPTION': ('rotas_sessao',),
    'DOCUMENT_TITLE': ('chat', 'conversas', 'escopo', 'rotas_sessao'),
    'FOLLOWUPS': ('conversas',),
    'FastAPI': ('nucleo',),
    'Field': ('chat', 'rotas_sessao'),
    'File': ('rotas_documentos',),
    'Form': ('rotas_documentos',),
    'GRAPH_QUESTIONS': ('rotas_sessao',),
    'HTTPException': ('chat', 'conversas', 'rotas_documentos', 'rotas_sessao'),
    'Header': ('chat', 'rotas_documentos', 'rotas_sessao'),
    'INJECTION_FILTER': ('sumario',),
    'JSONResponse': ('nucleo',),
    'Literal': ('chat', 'rotas_documentos', 'rotas_sessao'),
    'MODEL': ('chat',),
    'NATIVE_EMBED_MODEL': ('escopo',),
    'NATIVE_ENABLED': ('chat', 'escopo', 'rotas_sessao'),
    'NATIVE_RERANK_MODEL': ('escopo',),
    'QUESTIONS': ('rotas_sessao',),
    'Request': ('nucleo',),
    'Response': ('nucleo',),
    'SYSTEM_PROMPT_EXTRA': ('chat',),
    'StreamingResponse': ('chat',),
    'StringConstraints': ('chat',),
    'UUID': ('chat', 'rotas_sessao'),
    'UploadFile': ('rotas_documentos',),
    'asyncio': ('rotas_sessao',),
    'auth': ('chat', 'conversas', 'rotas_documentos', 'rotas_sessao'),
    'documents': ('chat', 'estado', 'nucleo', 'rotas_documentos', 'rotas_sessao', 'sumario'),
    'friendly_error': ('chat',),
    'gateway_settings': ('chat',),
    'get_client': ('conversas', 'estado', 'sumario'),
    'json': ('conversas',),
    'load_dotenv': ('nucleo',),
    'logging': ('chat', 'conversas', 'estado', 'nucleo', 'rotas_documentos', 'sumario'),
    'lru_cache': ('chat',),
    'model_validator': ('chat',),
    'observability': ('chat', 'conversas', 'nucleo', 'rotas_documentos', 'rotas_sessao'),
    'os': ('chat', 'concorrencia', 'nucleo', 'rotas_sessao', 'sumario'),
    'queue': ('chat',),
    'rag_graph': ('chat',),
    're': ('escopo', 'nucleo'),
    'telemetry': ('nucleo',),
    'threading': ('chat', 'concorrencia', 'estado', 'sumario'),
    'time': ('estado', 'nucleo', 'sumario'),
    'uuid4': ('nucleo',),
    'verify_tenant_identity': ('nucleo',),
}

class _Pacote(types.ModuleType):
    def __getattr__(self, nome):
        modulo = _DONO.get(nome) or (_IMPORTADOS.get(nome) or (None,))[0]
        if modulo is None:
            raise AttributeError(f"module {__name__!r} has no attribute {nome!r}")
        # the package's own submodule, not sys.modules: a re-import elsewhere must not cross the wires
        return getattr(self.__dict__[modulo], nome)

    def __setattr__(self, nome, valor):
        if nome in _DONO:
            raise AttributeError(
                f"{nome!r} mora em {__name__}.{_DONO[nome]}: troque lá, senão quem chama não vê a troca"
            )
        if nome in _IMPORTADOS:
            raise AttributeError(
                f"{nome!r} é importado por {', '.join(f'{__name__}.{m}' for m in _IMPORTADOS[nome])}: troque em cada um"
            )
        super().__setattr__(nome, valor)


sys.modules[__name__].__class__ = _Pacote
