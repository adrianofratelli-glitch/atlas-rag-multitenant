# Changelog

## Unreleased

- Segurança: `pypdf` 7.2 ou mais novo (dois alertas altos: CMap malicioso consumia memória demais). Nas 209 páginas do acervo, só mudam espaços do texto extraído; o índice existente segue válido, sem reindexar.
- Remove código sem uso: `telemetry.enabled` e um auxiliar do benchmark. Sem mudança de comportamento.
- Privacidade: pergunta e histórico passam por máscara de PII (`backend/privacidade.py`) na entrada do `/api/chat`, antes de LLM, embedding, rerank e da conversa salva. Antes iam crus. Sem a `pov-shared`, a máscara cobre e-mail, CPF, CNPJ e celular.
- Eval: `eval/latency.py` mede primeiro token e total do chat pela API de verdade, uma pergunta por vez, sem gravar conversa nem checkpoint no banco da demo.
- Clean Code: os `__init__` dos pacotes nascidos das divisões resolvem nomes pelos submódulos do próprio pacote (`self.__dict__`), não por `sys.modules`: um re-import em outro ponto (como fazem os testes) não mistura o estado de duas cópias. Sem mudança de comportamento.
- Clean Code: `backend/api.py` (926 linhas) virou o pacote `backend/api/` com dez submódulos por área (`nucleo`, `chat`, `rotas_sessao`, `rotas_documentos`, `sumario`, `conversas`, `estado`, `concorrencia`, `escopo`, `prompts`), todos abaixo de 300 linhas. `uvicorn backend.api:app` segue igual e o OpenAPI sai idêntico byte a byte. Cada nome mora em um submódulo e os outros o leem como `modulo.NOME`; ler `api.X` resolve no dono, e trocar `api.X` (monkeypatch) falha dizendo em qual submódulo trocar, para que um teste não passe sem a troca valer. Testes passaram a trocar no dono; suíte igual (238).
- Demo (decisão de 2026-11-13, emenda ao ADR 0001): sem `RAG_DEMO_PASSWORD`, `POST /api/session` emite o perfil restrito sem senha e a UI troca de perfil sem perguntar (`/api/config` → `auth.restricted_requires_password`). Com a variável, senha checada como antes. Risco aceito: sem senha, quem alcança a API consegue o restrito; o nível continua vindo só do token verificado, com os mesmos filtros e o isolamento entre tenants.
- Segurança (avaliação ao vivo de 2026-11-12): o nível de acesso passa a ser decidido no servidor por token assinado (`backend/auth.py`, `POST /api/session`, `RAG_DEMO_LOGIN`, `RAG_AUTH_SECRET`; ADR 0001). Antes, `access_level: "restrito"` no corpo do chat, sem credencial, devolvia o trecho restrito. Também corrigidos: evidência e entidades do Graph-RAG sem filtro de nível (upload restrito aparecia para o perfil público), `/api/history` sem tenant nem nível, listagem de documentos com nomes restritos, `access_levels=[]` tratado como acesso total, e o primeiro upload de um tenant novo falhando por falta de `kg_communities`. Revisão: o nível restrito do emissor de demo exige `RAG_DEMO_PASSWORD` (sem ela, só público); jobs de upload restrito e `DELETE` seguem o nível (404 igual ao inexistente); o pipeline mascarado do Graph-RAG é sinalizado (`pipeline_redacted`). Revisão 2: upload sem perfil com o nome de um documento restrito responde 404 antes de gravar (com `reset=true` ele apagava os trechos restritos), erro de "já indexado" sem contagem, 1 s de atraso na senha errada, marcador do `$nin` sem contagem e tabela de modelo de ameaça no ADR. Revisão 3 (corrida no upload): checagem repetida no worker considerando jobs na fila, arquivo por job e `reset` limitado aos níveis concedidos; `/api/session` assíncrono. Revisão 4: `DELETE` filtra os níveis concedidos no próprio `delete_many` e o boot limpa arquivos de job órfãos. Novo `eval/isolation_eval.py` (canários de tenant e de nível, injeção em documento, credencial forjada) e `tests/test_access_control.py` (45 testes; suíte 192 → 237).
- Correção: `/api/health` reaproveita o ping ao Atlas por 3 s (antes pagava ~0,5 s em toda chamada e estourava o probe de 0,8 s do Portal, que marcava a PoV como degradada logo após subir).
- Reorganização do repositório no layout padrão das PoVs: os módulos de runtime saíram da raiz para `backend/` (`agent`, `config`, `db`, `ingest`, `build_graph`, `graph_extract`, `graph_retrieval`, `native_retrieval`, `rag_graph`, `llm_gateway`, `resilience`, `observability`, `telemetry`) e os scripts de setup para `scripts/` (`setup_db.py`, `setup_db_native.py`). Os nomes dos arquivos não mudaram; os imports passam a ser `backend.<módulo>`. `uvicorn backend.api:app` segue igual. A ingestão e o build do grafo por linha de comando agora são `python -m backend.ingest` e `python -m backend.build_graph` (os dois também rodam no fluxo de upload, por isso ficam em `backend/`); o setup é `python scripts/setup_db_native.py`. Dockerfile copia `backend/` e `scripts/` em vez de `*.py`. Sem mudança de comportamento: a suíte (190 testes) passa igual antes e depois.
- `eval/graph_audit.py`: a failed judging batch is no longer written as `suporte: None` silently. It is retried with more output room and then item by item; the parser accepts a JSON block after prose; the report gains a `julgados` column; `--fill-missing` re-judges only the unjudged items of an existing `graph_audit.jsonl`. The first run had left 16 of 40 relations unjudged, so the published "relations 75% supported" covered 24 items. With all 40 judged: 80% supported, 18% partial, 2% unsupported (entities unchanged: 80/20/0). `tests/test_graph_audit.py` (5 tests, no network).

## 1.4.1 (2026-10-16)

Graph-RAG evaluation made robust, and the pending items of 1.4.0 closed.

- Eval: 12 relational + 8 local questions, the judge reads every pair in both A/B orders (a win only when both agree), same 3,000-token output cap for every setup. Final numbers: the graph beats 8-chunk hybrid retrieval 9/0/3 on relational questions and is close to a 32-chunk hybrid with similar context (5/4/3), citing about twice as many actions and objectives; local facts are about even. The 1.4.0 numbers (5/1 against the wide hybrid) came from a smaller sample and one-order judging.
- `ANTHROPIC_MAX_TOKENS` default 1500 → 3000, the same for both engines: graph enumerations were cut mid-table.
- Entity resolution: human merge vetoes (`graph_merge_vetoes` in `client_config.json`), enforced through transitive merges too.
- `eval/human_review.py`: blind spreadsheet for human labels (audit items and answer pairs, judge verdict hidden) and human × judge agreement with Cohen's kappa.
- `scripts/graph_entry_scale_test.py`: entry search (`autoEmbed` + `$rankFusion`) plus traversal end to end on synthetic entities.
- UI: wide tables scroll inside the side-by-side columns; README screenshots for the Graph-RAG tab, side-by-side mode and traversal modal.

## 1.4.0 (2026-10-16)

Graph-RAG on the same database, as a layer over hybrid retrieval.

- Updates compatible dependencies and security floors; aligns version metadata between the app and the frontend.
- Graph-RAG tab over the same reference corpus and database. `build_graph.py` extracts typed entities and relations with Claude (through the gateway, cached per chunk text), resolves them by name, code and acronym, groups communities offline (Louvain) and writes `kg_entities` / `kg_communities` with `$jsonSchema` validation, `autoEmbed` vector indexes and an Atlas Search index. `graph_retrieval.py` answers in one aggregation: `$rankFusion` over entities, `$lookup` + `$graphLookup` (hubs not crossed), `$lookup` of cited chunks with `$rerank`, `$unionWith` direct hybrid chunks and community summaries. `/api/chat` takes `engine: "hybrid" | "graph"`; a graph failure falls back to hybrid retrieval.
- UI: Graph-RAG tab with an animated traversal of the real subgraph (`GraphPanel`, `GraphTraversal`, `GraphModal` with declared limits) and a side-by-side mode against hybrid retrieval (`CompareView`).
- `eval/graph_compare.py`: both engines on relational and local questions, blind LLM judge plus objective counts. `scripts/reset_demo.py` rebuilds the graph after re-ingestion (chunk `_id`s change).
- Graph-RAG evaluation hardening: wide-hybrid control with the same context budget (`final_n` on `/api/chat`, eval only), extraction audit (`eval/graph_audit.py`), entity resolution pass with `$vectorSearch` over the entities plus an LLM decision on candidate pairs, diff writes by content hash, `scope` on every graph document and stage.
- Upload graph: each upload gets its own graph at the end of ingestion (`scope: "uploads"`, TTL with its chunks, deleted with the document); the upload tab switches between hybrid and hybrid + graph per question.
- `scripts/graph_scale_test.py`: traversal latency on a synthetic graph of 10k–1M entities in a throwaway `*_test` database (≈3 ms server-side at 100k, ≈21 ms at 1M with the hub cutoff).
- Results on the reference corpus: graph beats hybrid retrieval with the same context budget on 5 of 6 relational questions and loses 3 of 4 single-passage facts; extraction audit 80% / 75% of sampled entities / relations fully supported, none unsupported. Details in the README.
- Tests: `tests/test_graph_rag.py`, `frontend/tests/graphLayout.test.mjs`.

## 1.3.1 (2026-10-08)

Fixes from an independent review.

- Fix (tenant isolation): the page outline appended to the system prompt filtered by access level and document but not by `metadata.client_id`, so a chunk of another tenant in the same collection with the same `source` reached the prompt, and the in-memory cache kept it after the chunk was deleted. The outline now uses the same tenant + ACL + source filter as retrieval, goes through the prompt-injection filter, is labelled as a page map (not evidence), and its cache is keyed by tenant, cleared on every upload/delete and limited to 60 s.
- Fix (tenant isolation): document listing, workspace scope, base-corpus protection, delete and `ingest(reset=True)` are tenant-scoped too; a same-named document of another tenant is never listed, counted or deleted.
- Fix: an upload was reported `done` before the search indexes could return it (about 9 s of false "no evidence" answers). The job now stays in phase `indexing` until a tenant-filtered `$searchMeta` and `$vectorSearch` find it; on timeout it ends with `searchable: false` and the UI says so.
- Tests: `tests/test_auxiliary_context_isolation.py` (cold leak, leak after delete, cache invalidation, tenant-scoped helpers, upload readiness).
- Local venv: `pov-shared` editable install refreshed to 0.2.0 (`uv pip install --no-deps -e ../_shared`); `openinference-instrumentation-anthropic>=2.1.7,<3` in `requirements-ingest.txt` (2.1.5 broke `ChatAnthropic` with tracing on). Checked: `TRACE_SINK=console` + a streamed Grove turn works.

## 1.3.0 (2026-10-06)

Hardening after an adversarial review.

- Fix: an upload named like a reference-corpus document, sent with "reindex", deleted the whole reference document (`ingest(reset=True)` deletes by `metadata.source`). The upload is now refused (422) and a TTL ingestion never deletes permanent chunks.
- `scripts/reset_demo.py`: indexes, corpus, embeddings (`autoEmbed`), cleanup of uploads, conversations and checkpoints, and a readiness probe, in one idempotent command. `ingest.py` and `setup_db.py` now refuse a database that does not end in `_test` unless `ALLOW_DEMO_DB_WRITE=1`.
- Resilience on by default: Claude retry before the first token (3 attempts), 120 s generation ceiling, Voyage retry on the classic path (3 attempts), prompt-injection filter on retrieved passages. Each variable only tunes or disables.
- Atlas not answering any retrieval path is a readable error instead of a "no evidence" refusal.
- LLM destination is always explicit (`llm_gateway.py`): Grove settings from `pov-shared`, or a declared `ANTHROPIC_BASE_URL`.
- LangGraph checkpoints expire (30 days) and turns without `thread_id` no longer share one null thread.
- Input hardening: 413 on oversized uploads from `Content-Length`, bounded upload read, source names capped at 200 characters, sanitised `X-Request-Id`.
- Docker image copies every root module (it was missing five and failed on import).
- `tests/test_hardening_adversarial.py` (32 tests). axios 1.20 (npm audit clean).

## 1.2.0 (2026-10-02)

Shows why one database is enough.

- Architecture drawing (`docs/architecture/one-database.svg`): a typical RAG stack (OLTP database, ETL/CDC, search engine, vector database, embedding and rerank APIs) next to this PoV, where embedding, lexical and vector search, fusion and rerank run in one aggregation on one Atlas cluster. In the README and the briefing.
- UI: a side panel beside the chat (screens 1280 px and wider) draws the same pipeline and follows each question. While the aggregation runs the candidates pulse in both branches; afterwards a 10 s loop replays it with that question's real sizes: 15 + 15 candidates, `$rankFusion`, `$rerank` over up to 30, and only 8 through `$limit`, coloured by the branch that found them. Before the first question it stays still. Narrow screens get a "ver arquitetura" modal instead.
- Native stats now carry the funnel sizes as sent in the pipeline (`branch_limit`, `rerank_candidates`, `final_n`).
- UI: the engine strip reads "1 aggregation no Atlas" on the native path, and per-turn latency is no longer shown on screen (still in the SSE `meta` event and `/api/metrics`).

## 1.1.0 (2026-10-02)

Retrieval moves into MongoDB Atlas 9.

- Native retrieval path (`RAG_NATIVE=1`): one aggregation runs `$rankFusion` over a vector branch (Automated Embedding, `voyage-4`) and a lexical branch (BM25), then `$rerank` (`rerank-3`). The app no longer generates vectors or calls a rerank API at query time. Generation is unchanged.
- Ingestion without client-side embeddings and without the embedding rate-limit pauses (`setup_db_native.py`, `EMBED_MODE`).
- Failures degrade instead of breaking the turn: a failing reranker or embedding model falls back to lexical-only and is flagged in the stats.
- Fix: every client that disconnected mid-stream leaked a chat concurrency slot, so four dropped connections left the API answering 429 until restart. The slot now follows the generating thread and generation stops once the client is gone.
- Fix: upload expiry was serialized without a time zone, so a 24 h TTL showed as 26 h at UTC-3.
- Fix: chunks found only by the lexical branch no longer show a 0% vector score.
- Refusal floor follows the active reranker (0.65 native, 0.6 classic), chosen on the calibration split and confirmed on the test split.
- UI: leaner engine strip, four starter questions, a hero that states the one-database/one-query architecture, and a friendly message when the concurrency limit is hit. Screenshots recaptured.
- UI: MongoDB 2026 "Dark Stage v4" layout (darker tokens, local Special Gothic / Source Code Pro, stair and grid motifs, staggered motion).
- Eval: `EVAL_TAG` and `EVAL_SOURCES` to compare configurations and corpora side by side. On the same 303 chunks, recall@1 went from 0.842 to 0.868 and nDCG@8 from 0.920 to 0.939; with reranking the gap is within noise, and the clearest gain is the embedding model.
- `autoEmbed` and `rerank-3` are previews in the MongoDB docs.

## 1.0.0 (2026-09-30)

First public release.

- Repository rebuilt with a clean, single-commit history.
- English README and repository description, with screenshots captured against a real Atlas cluster.
- MIT license.
- Internal notes, presentation decks, test-output snapshots, and tooling configuration removed from the repository.
