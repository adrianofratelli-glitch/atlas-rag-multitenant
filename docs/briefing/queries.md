# Queries, pipelines e índices MongoDB

> Números de linha podem ficar defasados após mudanças: a fonte atualizada é [MAPA_DO_CODIGO.md](../MAPA_DO_CODIGO.md).

> Toda query/aggregation/índice real do repositório, extraída do código (não inventada). Para cada uma: onde está, o que faz, exemplo mascarado, e por quê existe. Se você chegou aqui procurando "onde está a query X" para responder ao gestor, use os títulos abaixo como índice.

**Cuidado com dado sigiloso**: o corpus real de um tenant pode conter dado processual. Os exemplos abaixo usam nomes de arquivo e nomes de tenant fictícios (`documento-x.pdf`, `tenant-x`). Nunca cole aqui `_id`, `thread_id`, texto de chunk ou nome de banco de um tenant real.

Total nesta versão: **9 aggregation pipelines / operações de leitura ou escrita distintas** sobre `documents`/`conversations`, **4 índices** (2 de Atlas Search/Vector Search + 2 TTL), e as chamadas de escrita da ingestão.

---

## Pipeline nativo (RAG_NATIVE=1)

**Onde:** `backend/native_retrieval.py::build_native_pipeline`. Um único aggregation substitui as duas buscas, o RRF em Python e o rerank pelo SDK.

```python
[
  {"$rankFusion": {"input": {"pipelines": {
      "vector":  [{"$vectorSearch": {"index": "vector_index", "path": "text", "query": "<pergunta>",
                   "model": "voyage-4", "numCandidates": 225, "limit": 15,
                   "filter": {"$and": [{"metadata.client_id": "tenant-x"},
                                       {"metadata.nivel_acesso": {"$in": ["publico"]}}]}}}],
      "lexical": [{"$search": {"index": "text_index", "compound": {
                   "must": [{"text": {"query": "<pergunta>", "path": "text"}}],
                   "filter": [{"in": {"path": "metadata.client_id", "value": ["tenant-x"]}}]}}},
                  {"$limit": 15}]}},
    "scoreDetails": True}},
  {"$set": {"fusion_score": {"$meta": "score"}, "score_details": {"$meta": "scoreDetails"}}},
  {"$match": {"text": {"$type": "string", "$ne": ""}}},      # $rerank falha se o campo não existir
  {"$rerank": {"model": "rerank-3", "query": {"text": "<pergunta>"}, "path": "text", "numDocsToRerank": 30}},
  {"$set": {"rerank_score": {"$meta": "score"}}},
  {"$limit": 8},
]
```

**Índice `vector_index` do caminho nativo** (`scripts/setup_db_native.py`): `{"type": "autoEmbed", "modality": "text", "path": "text", "model": "voyage-4"}` mais os três `filter` (`nivel_acesso`, `source`, `client_id`). Não há campo `embedding` nos documentos.

**Observação de `scoreDetails`:** o ramo em que o chunk não apareceu vem com `rank: "NA"` e `value: 0`; só `rank` inteiro conta como acerto daquele ramo.

## Graph-RAG (aba Graph-RAG, `engine: "graph"`)

**Onde:** `backend/graph_retrieval.py::build_graph_pipeline`, chamado por `backend/agent.py::_retrieve_graph`. Um único aggregation em `kg_entities`: acha as entidades de entrada, percorre o grafo, busca e reranqueia os trechos citados e traz os sumários de comunidade.

```python
db.kg_entities.aggregate([
  # 1. entidades de entrada: busca vetorial (autoEmbed) + léxica (nome, sigla, código), fundidas
  {"$rankFusion": {"input": {"pipelines": {
      "vector":  [{"$vectorSearch": {"index": "kg_vector_index", "path": "text", "query": "<pergunta>",
                   "model": "voyage-4", "numCandidates": 150, "limit": 10,
                   "filter": {"client_id": "tenant-x"}}}],
      "lexical": [{"$search": {"index": "kg_text_index", "compound": {
                   "should": [{"text": {"query": "<pergunta>", "path": "name", "score": {"boost": {"value": 3}}}},
                              {"text": {"query": "<pergunta>", "path": "aliases", "score": {"boost": {"value": 2}}}},
                              {"text": {"query": "<pergunta>", "path": "description"}},
                              {"text": {"query": "<pergunta>", "path": "name", "fuzzy": {"maxEdits": 1, "prefixLength": 2}}}],
                   "minimumShouldMatch": 1,
                   "filter": [{"equals": {"path": "client_id", "value": "tenant-x"}}]}}},
                  {"$limit": 10}]}},
    "scoreDetails": True}},
  {"$limit": 6},
  {"$set": {"seed_score": {"$meta": "score"}, "score_details": {"$meta": "scoreDetails"}}},
  # 2. 1º salto: todos os vizinhos diretos (inclusive hubs), pelos dois sentidos (campo `links`)
  {"$lookup": {"from": "kg_entities", "localField": "links", "foreignField": "_id", "as": "hop1",
               "pipeline": [{"$match": {"client_id": "tenant-x"}}, {"$project": {...}}]}},
  # 3. saltos seguintes: recursivo, partindo só dos vizinhos que não são hub
  {"$graphLookup": {"from": "kg_entities",
                    "startWith": "<links dos vizinhos com degree <= 40>",
                    "connectFromField": "links", "connectToField": "_id", "as": "hop2",
                    "maxDepth": 0, "depthField": "hop",
                    "restrictSearchWithMatch": {"client_id": "tenant-x", "degree": {"$lte": 40}}}},
  {"$project": {...,"neighbors": "<hop1 + hop2, ordenados por salto e grau, até 60 por entrada>"}},
  {"$group": {"_id": None, "seeds": {"$push": "$$ROOT"}}},
  # 4. trechos citados: das entidades de entrada, das arestas delas, dos vizinhos diretos (nessa prioridade)
  {"$set": {"evidence_ids": "<até 60 _id de chunk>"}},
  {"$lookup": {"from": "documents", "let": {"ids": "$evidence_ids"}, "as": "evidence", "pipeline": [
      {"$match": {"$expr": {"$in": ["$_id", "$$ids"]}, "metadata.client_id": "tenant-x",
                  "metadata.expires_at": {"$exists": False}}},          # só o corpus base
      {"$match": {"text": {"$type": "string", "$ne": ""}}},
      {"$rerank": {"model": "rerank-3", "query": {"text": "<pergunta>"}, "path": "text", "numDocsToRerank": 60}},
      {"$set": {"rerank_score": {"$meta": "score"}}},
      {"$limit": 8}]}},
  {"$set": {"kind": "graph"}},
  # 5. trechos diretos: o pipeline nativo da aba de referência (busca híbrida), limitado a 4
  {"$unionWith": {"coll": "documents", "pipeline": [
      {"$rankFusion": {...}}, {"$rerank": {...}}, {"$limit": 4}, {"$set": {"kind": "direct"}}]}},
  # 6. perguntas globais: sumários de comunidade, na mesma ida ao banco
  {"$unionWith": {"coll": "kg_communities", "pipeline": [
      {"$vectorSearch": {"index": "kg_community_vector_index", "path": "text", "query": "<pergunta>",
                         "model": "voyage-4", "numCandidates": 50, "limit": 2, "filter": {"client_id": "tenant-x"}}}]}},
])
```

**Por que `$lookup` + `$graphLookup` e não só `$graphLookup`:** um objetivo estratégico citado por cem ações é um hub. O 1º salto precisa mostrá-lo (é informação), mas atravessá-lo levaria a quase o grafo inteiro em dois saltos. `$graphLookup` não tem "inclua, mas não expanda": o `$lookup` traz o 1º salto completo, e o `$graphLookup` parte só dos vizinhos que não são hub, com `restrictSearchWithMatch` barrando hubs. `GRAPH_HOPS=1` remove o `$graphLookup`.

**Por que `links` e não `relations.target`:** as arestas ficam no nó de origem (`unidade --responsavel_por--> ação`). Percorrer `relations.target` só seguiria saídas, e uma ação nunca chegaria à unidade responsável. `links` guarda os vizinhos nos dois sentidos; `relations` guarda o tipo e a direção, para os fatos do prompt.

**Por que os trechos diretos:** na primeira rodada do eval, o grafo puro perdeu as 4 perguntas factuais locais ("qual o prazo da ação X" virava "não encontrei"), porque só lia trechos citados pelo subgrafo. Os trechos diretos e os do grafo disputam as 8 vagas pelo score do mesmo `$rerank` (`graph_retrieval.merge_evidence`); cada fonte volta com a origem (`grafo`, `vetorial`, `léxico`).

**Código na pergunta:** `query_codes` extrai códigos ("AG56", "ON 02") e o ramo léxico ganha `{"in": {"path": "code", ...}, "score": {"constant": {"value": 100}}}`. Com `boost` 5 o código perdia para o BM25 de termos genéricos do corpus.

**Saída:** um documento `kind: "graph"` (entradas, vizinhos, `evidence` reranqueada, `evidence_candidates`) e até 2 documentos `kind: "community"`. `graph_retrieval.parse_graph_rows` monta nós (menor salto vence), arestas internas ao subgrafo, triplas para o prompt, a proveniência de cada trecho (`via`) e o recorte desenhado na UI (estratificado por salto, máximo 40 nós).

**Falha:** exceção ou nenhuma entidade de entrada → `_retrieve_native` (busca híbrida) com `stats.graph_degraded = true`; a UI avisa que a resposta não veio do grafo.

### Coleções e índices do grafo (`backend/build_graph.py`)

| Coleção / índice | Tipo | Definição |
|---|---|---|
| `kg_entities` | coleção com validação de schema (`$jsonSchema`, `strict`) | `{_id: "tipo:nome-normalizado", name, type, code, aliases, description, sources, chunk_ids, mentions, relations: [{target, type, description, chunk_ids, sources}], links, degree, community, client_id, text}` |
| `kg_entities.kg_vector_index` | vectorSearch | `autoEmbed` em `text` (`voyage-4`) + filtros `client_id`, `scope`, `type`, `sources` |
| `kg_entities.kg_text_index` | search | `name` (`lucene.portuguese` + `autocomplete`), `aliases`, `description` (`lucene.portuguese`), `code`/`client_id`/`scope`/`type`/`sources` (`token`) |
| `kg_entities.client_scope_type`, `links`, `uploads_ttl`, `upload_source` | B-tree / TTL | `{client_id, scope, type}`; `{links: 1}` (travessia reversa); `expires_at` com `expireAfterSeconds: 0` (grafo de upload); `upload_source` esparso. `_id` já serve o `connectToField` |
| `kg_communities` | coleção com validação de schema | `{_id: "community:N", title, summary, entity_ids, top_entities, size, sources, chunk_ids, client_id, text}` |
| `kg_communities.kg_community_vector_index` | vectorSearch | `autoEmbed` em `text` + filtros `client_id`, `scope` |
| `_meta.graph_build` | documento | data, modelo, contagens por tipo; lido por `/api/config` |

**Escopo:** todo documento do grafo tem `scope` (`"base"` ou `"uploads"`), e todo estágio filtra por ele junto com `client_id`: `filter` do `$vectorSearch`, `equals` do `$search`, `$match` do `$lookup`, `restrictSearchWithMatch` do `$graphLookup`. No escopo `uploads` a evidência exige `metadata.expires_at` presente e `metadata.source` nos documentos marcados; não há comunidades.

**Nível de acesso no grafo** (desde 2026-11-12; `build_graph_pipeline(..., denied_sources=...)`): a evidência (`$lookup` em `documents`) filtra `metadata.nivel_acesso: {"$in": access_levels}`, como a busca híbrida. As entidades não guardam nível; `documents.denied_sources(levels)` faz um `distinct("metadata.source", {client_id, "metadata.nivel_acesso": {"$nin": levels}})` (cache por `corpus_version`) e toda entidade cujo `sources` cita um desses documentos sai de todos os estágios: `{"sources": {"$nin": negados}}` no `filter` do `$vectorSearch`, `mustNot: [{"in": {"path": "sources", ...}}]` no `$search`, e o mesmo `$nin` no `$match` do `$lookup` e no `restrictSearchWithMatch` do `$graphLookup`. Com algum documento negado, as comunidades saem (o sumário é texto gerado sobre várias entidades). Falha fechada: uma entidade citada num documento público e num restrito some para o perfil público. Antes disso, um upload restrito aparecia na aba Graph-RAG do perfil público.

**Escritas (`sync_collection`):** por diferença. Cada documento ganha `hash` do conteúdo; o build lê `{_id, hash}` do escopo, regrava só o que mudou (`ReplaceOne` com `upsert`) e apaga o que sumiu (`DeleteOne`), em `bulk_write` de 500. Reconstruir inteiro fazia o autoEmbed reembedar todas as entidades e deixava a aba sem grafo entre o delete e o insert.

**Passe de duplicatas (`find_duplicate_candidates` + `confirm_merges`):** para cada entidade, um `$vectorSearch` no próprio `kg_vector_index`, filtrado por tipo, devolve os vizinhos com score até 0,05 abaixo do score da própria entidade (piso 0,85; a entidade contra o próprio texto dá ~0,92, não 1,0). Soma-se um sinal léxico: sigla ou alias de uma entidade igual ao nome de outra ("Projudi/PJD" × alias "PJD"), ignorando partes com dígito (o "2021" de "Lei 14.133/2021" ligaria todas as normas do ano). Códigos diferentes nunca viram par. O LLM decide só esses pares, em lotes de 12, com resposta explícita por par; as fusões confirmadas reentram em `graph_extract.resolve(merges=...)`. Cache em `.graph_cache/merges.jsonl` e `confirmed_merges.json` (este invalida sozinho se o critério do prompt mudar). **Veto humano:** `graph_merge_vetoes` no `client_config.json` (pares de nomes, fora do git) impede que dois nomes terminem na mesma entidade, inclusive por transitividade (A = C e C = B); a fusão que violaria o veto é ignorada em `resolve`.

**Grafo de upload (`build_upload_graph`):** no fim do job de upload (fase `graph`), o mesmo pipeline sobre os chunks daquele `source`, com `scope: "uploads"`, `_id` prefixado `up:<source>:`, `upload_source` e o mesmo `expires_at` dos chunks; o índice TTL `kg_entities.uploads_ttl` varre os dois juntos. Remover o documento apaga o grafo dele; `scripts/reset_demo.py` apaga todos os grafos de upload. Passa pela guarda `assert_writable_db`. A extração usa cache local `.graph_cache/` (fora do git, cita o corpus), chaveado por modelo + prompt + texto do chunk: reconstruir depois de `scripts/reset_demo.py` (os chunks ganham `_id` novos) não chama o LLM, e o reset já reconstrói sozinho.

**O que fica fora do banco, de propósito:** a extração (Claude pelo gateway), a resolução de entidades (`graph_extract.resolve`: nome normalizado, código, sigla) e a detecção de comunidades (Louvain, `networkx`). O MongoDB não tem algoritmo de grafo; o resultado desses passos é o que mora no Atlas.

## Índices

### 1. `vector_index` — Atlas Vector Search

**Onde:** `scripts/setup_db.py:50-66`

```python
vector_def = {
    "fields": [
        {"type": "vector", "path": "embedding", "numDimensions": 1024, "similarity": "cosine"},
        {"type": "filter", "path": "metadata.nivel_acesso"},
        {"type": "filter", "path": "metadata.source"},
        {"type": "filter", "path": "metadata.client_id"},
    ]
}
docs.create_search_index({"name": "vector_index", "type": "vectorSearch", "definition": vector_def})
# ou, se já existe:
docs.update_search_index("vector_index", vector_def)
```

**O que faz:** índice de busca vetorial sobre `documents.embedding` (1024 dimensões, porque o modelo de embedding é `voyage-3`), com similaridade coseno. Os três campos `filter` permitem restringir a busca vetorial por ACL (`nivel_acesso`), por documento (`source`) e por tenant (`client_id`) **dentro** do próprio `$vectorSearch` — não depois.

**Por que existe:** sem o campo `filter`, o controle de acesso e o isolamento multi-tenant teriam que ser aplicados depois da busca vetorial — o que deixaria conteúdo restrito/de outro tenant influenciar o ranqueamento (o candidato "ocuparia vaga" entre os `numCandidates`/`limit` antes de ser descartado). O script roda `update_search_index` mesmo quando o índice já existe: um índice antigo sem `metadata.client_id`, por exemplo, quebraria a garantia de isolamento em silêncio após um deploy.

### 2. `text_index` — Atlas Search (BM25 / lexical)

**Onde:** `scripts/setup_db.py:69-79`

```python
text_def = {"mappings": {"dynamic": False, "fields": {
    "text": {"type": "string"},
    "metadata": {"type": "document", "fields": {
        "nivel_acesso": {"type": "token"},
        "source": {"type": "token"},
        "client_id": {"type": "token"},
    }},
}}}
docs.create_search_index({"name": "text_index", "type": "search", "definition": text_def})
```

**O que faz:** índice de texto completo (BM25) sobre `documents.text`, com `nivel_acesso`/`source`/`client_id` indexados como `token` para viabilizar `compound.filter` no `$search`.

**Por que existe:** é a metade lexical da busca híbrida — cobre os casos em que busca vetorial erra (sigla, número de processo/norma, nome próprio exato). `dynamic: False` é deliberado: indexar campo que ninguém consulta é custo de índice sem retorno.

### 3. `updated_at_ttl` — TTL de conversas

**Onde:** `scripts/setup_db.py:29-33`

```python
db["conversations"].create_index(
    "updated_at",
    name="updated_at_ttl",
    expireAfterSeconds=int(timedelta(days=retention_days).total_seconds()),  # padrão 30 dias
)
```

**Por que existe:** dado de demo que nunca expira vira custo (e volume) para sempre. `CONVERSATION_RETENTION_DAYS` controla a janela.

### 4. `uploads_ttl` — TTL de uploads de demo

**Onde:** `scripts/setup_db.py:38-42`

```python
db["documents"].create_index(
    "metadata.expires_at",
    name="uploads_ttl",
    expireAfterSeconds=0,   # expira exatamente no timestamp gravado no campo
)
```

**Por que existe:** documento enviado pela tela durante uma demo/reunião é descartável — expira sozinho (`UPLOAD_TTL_HOURS`, padrão 24h). O corpus base (ingerido por CLI) **nunca** grava `metadata.expires_at`, e o monitor de TTL do MongoDB ignora documentos em que o campo indexado está ausente — é essa ausência, e não um campo `is_demo`, que protege o corpus de referência de expirar junto. Essa mesma ausência/presença também é usada como fronteira lógica entre os dois "workspaces" da UI (ver query 8).

---

## Buscas de recuperação (o coração do RAG)

### 5. Busca vetorial — `$vectorSearch`

**Onde:** `backend/agent.py::_vector_pipeline` (linha 88), executada em `backend/agent.py::_retrieve` (`_run_vector`, linha 384; `aggregate` na 389).

```python
{"$vectorSearch": {
    "index": "vector_index",
    "path": "embedding",
    "queryVector": embedding,          # 1024 floats, voyage-3
    "numCandidates": top_k * 15,       # top_k default 15 -> 225 candidatos
    "limit": top_k,
    "filter": {"$and": [
        {"metadata.client_id": CLIENT_ID},
        {"metadata.nivel_acesso": {"$in": access_levels}},
        {"metadata.source": {"$in": sources}},   # só se a UI restringiu a documentos específicos
    ]},
}},
{"$project": {"text": 1, "metadata": 1, "vector_score": {"$meta": "vectorSearchScore"}}}
```

**Exemplo mascarado de chamada** (pergunta conceitual, sem termo exato):
```python
collection.aggregate([
    {"$vectorSearch": {
        "index": "vector_index", "path": "embedding",
        "queryVector": [0.0123, -0.0456, "... 1024 floats ..."],
        "numCandidates": 225, "limit": 15,
        "filter": {"$and": [
            {"metadata.client_id": "tenant-x"},
            {"metadata.nivel_acesso": {"$in": ["publico"]}},
        ]},
    }},
    {"$project": {"text": 1, "metadata": 1, "vector_score": {"$meta": "vectorSearchScore"}}},
])
```

**O que faz:** encontra os `top_k` chunks mais próximos semanticamente da pergunta (embedding gerado com `voyage-3`), já filtrados por tenant, ACL e (opcionalmente) documentos selecionados na UI.

**Por que existe:** é a metade "semântica" da recuperação — encontra passagens relevantes mesmo quando a pergunta usa palavras diferentes do documento. `numCandidates = top_k * 15` dá folga ao algoritmo (HNSW) para não perder recall antes de aplicar o `limit`.

**Isolamento multi-tenant:** o filtro `metadata.client_id` é comentado no código como "defense in depth" — redundante hoje porque já existe um banco por tenant, mas se vira uma garantia real vale se a topologia mudar para banco compartilhado. Nunca remova esse filtro achando que é morto.

**Resiliência:** se o embedding da pergunta falhar (timeout/erro da VoyageAI), essa busca é pulada inteiramente e o pipeline degrada para lexical-only (ver `backend/agent.py::_retrieve`, linhas 372-382). Se a própria busca vetorial lançar exceção (índice fora, etc.), o erro é logado e o resultado tratado como lista vazia — não derruba o turno.

### 6. Busca lexical — `$search` (Atlas Search / BM25)

**Onde:** `backend/agent.py::_lexical_pipeline` (linha 112), executada em `backend/agent.py::_retrieve` (`_run_lexical`, linha 396; `aggregate` na 401).

```python
{"$search": {
    "index": "text_index",
    "compound": {
        "must": [{"text": {"query": query, "path": "text"}}],
        "filter": [
            {"in": {"path": "metadata.client_id", "value": [CLIENT_ID]}},
            {"in": {"path": "metadata.nivel_acesso", "value": access_levels}},
            {"in": {"path": "metadata.source", "value": sources}},  # opcional
        ],
    },
}},
{"$limit": top_k},
{"$project": {"text": 1, "metadata": 1, "search_score": {"$meta": "searchScore"}}}
```

**Exemplo mascarado** (pergunta com termo exato, ex. um número de processo/norma):
```python
collection.aggregate([
    {"$search": {"index": "text_index", "compound": {
        "must": [{"text": {"query": "prazo de vigência do plano diretor", "path": "text"}}],
        "filter": [
            {"in": {"path": "metadata.client_id", "value": ["tenant-x"]}},
            {"in": {"path": "metadata.nivel_acesso", "value": ["publico"]}},
        ],
    }}},
    {"$limit": 15},
    {"$project": {"text": 1, "metadata": 1, "search_score": {"$meta": "searchScore"}}},
])
```

**O que faz:** busca textual BM25 sobre `text`, com o mesmo filtro de ACL/tenant/documento do lado vetorial, aplicado dentro de `compound.filter` (não como `$match` posterior).

**Por que existe:** cobre exatamente o que a busca vetorial erra — sigla, número exato, nome próprio. Corpus jurídico/administrativo é feito disso.

**Resiliência:** se falhar, é logada e tratada como lista vazia — o pipeline degrada para vector-only.

### 7. Fusão (RRF) e rerank — não são queries MongoDB, mas fecham o pipeline

**Onde:** `backend/agent.py::_retrieve` (linhas 362-467; `retrieve_context` começa na 151); RRF nas linhas ~420-434, fallback `rrf_order` do rerank na ~467.

Não é uma query, é lógica Python: os resultados das duas buscas acima rodam **em paralelo** (`ThreadPoolExecutor`, 2 workers) e são fundidos por Reciprocal Rank Fusion:

```python
entry["rrf"] += 1.0 / (RRF_K + rank)   # RRF_K = 60
entry["matched_by"].add("vetorial" | "léxico")
```

Depois, o conjunto fundido passa por `voyage.rerank(query, documents, model="rerank-2", top_k=min(8, len(documents)))` — top 8 final. `matched_by` é o que alimenta o badge "vetorial"/"léxico" no `Sources` da UI (ver `ui-flows.md`).

**Por que existe:** RRF funde ranqueamentos de escalas diferentes (score vetorial e score BM25 não são comparáveis) sem precisar normalizar. Rerank é, segundo o autor do código, "o estágio que mais melhora a resposta final por token gasto" — separa "8 chunks que casaram" de "os 8 chunks que respondem". Se `rerank-2` falhar, mantém a ordem do RRF (degrada, não quebra).

---

## Sumário/outline do documento (para o system prompt cacheado)

### 8. `$match` + `$group` — outline por página

**Onde:** `backend/api/sumario.py::_get_document_outline` (filtro em `_outline_match`).

```python
get_client()[DB_NAME]["documents"].aggregate([
    {"$match": {"$and": [
        {"metadata.client_id": CLIENT_ID},                 # mesmo filtro de tenant da busca
        {"metadata.nivel_acesso": {"$in": access_levels}},
        {"metadata.source": {"$in": sources}},             # só se houver sources
    ]}},
    {"$sort": {"metadata.page": 1, "metadata.chunk_id": 1}},
    {"$group": {
        "_id": {"source": "$metadata.source", "page": "$metadata.page"},
        "preview": {"$first": "$text"},
    }},
    {"$sort": {"_id.source": 1, "_id.page": 1}},
    {"$limit": 200},
])
```

**O que faz:** monta um "sumário" (documento + página → início do conteúdo) usado dentro do bloco de instruções do system prompt do Claude.

**Por que existe:** dois motivos. (1) Ajuda o modelo a citar a página certa. (2) É um truque de prompt caching: a Anthropic só efetiva cache de prefixo acima de ~1024 tokens, e o bloco de instruções estáticas sozinho (~120 tokens) nunca chega lá — sem o outline, o `cache_control: ephemeral` seria um no-op silencioso. O outline é estável entre turnos (muda só quando o corpus muda), então empurra o bloco para cima do mínimo e o cache passa a valer de verdade. É cacheado em memória por 60 s (`OUTLINE_CACHE_TTL_S`), com chave `(CLIENT_ID, corpus_version, access_levels, sources)`; todo upload concluído e todo delete limpam o cache (`documents.register_corpus_change_hook`). Cada linha passa pelo mesmo filtro de prompt injection dos trechos, e o cabeçalho diz ao modelo que o sumário é mapa de páginas, não evidência.

**Atenção de segurança:** o sumário vai para o prompt junto com os trechos, então precisa do **mesmo** filtro da busca: tenant, nível de acesso e documentos. Dois bugs reais já passaram por aqui: (1) sem `access_levels` na chave, um chamador `publico` recebia pelo cache o sumário de um `restrito`; (2) até 2026-10-08 o `$match` não tinha `metadata.client_id`, e um chunk de outro tenant com o mesmo `source` entrava no prompt e ficava no cache depois do delete. Regressão em `tests/test_auxiliary_context_isolation.py`.

---

## Biblioteca de documentos (`backend/documents.py`)

### 9. Listagem de documentos com contagem de chunks — `$group` + `$facet`

**Onde:** `backend/documents.py::list_documents`.

```python
get_client()[DB_NAME]["documents"].aggregate([
    {"$match": {"metadata.client_id": CLIENT_ID}},        # tenant_filter(): todo helper deste módulo
    {"$group": {
        "_id": "$metadata.source",
        "chunks": {"$sum": 1},
        "file": {"$first": "$metadata.file"},
        "expires_at": {"$max": "$metadata.expires_at"},
        "nivel_acesso": {"$addToSet": "$metadata.nivel_acesso"},
    }},
    {"$match": {"_id": {"$ne": None}}},
    # perfil do chamador: documento com algum trecho fora dos níveis concedidos some da lista
    {"$match": {"nivel_acesso": {"$not": {"$elemMatch": {"$nin": levels}}}}},
    {"$facet": {
        "page": [{"$sort": {"_id": 1}}, {"$limit": 200}],   # DOCUMENTS_LIST_LIMIT
        "count": [{"$count": "n"}],
    }},
])
```

**O que faz:** agrupa os chunks por `metadata.source` (um documento = N chunks) e devolve, num único round-trip, a página de resultados (até 200) e a contagem total exata via `$facet` — é o que alimenta o painel "Documentos" da UI (`expiryLabel`, tag `restrito`, tag `base`).

**Por que existe:** `$facet` evita duas idas ao banco (uma para a página, outra para o `$count`) — o `$count` "de graça" é o que permite a UI avisar "há mais documentos do que os 200 mostrados" (`truncated`) em vez de cortar silenciosamente.

### 10. Resolução de workspace (base vs. uploads) — `distinct`

**Onde:** `backend/documents.py::sources_for_scope`.

```python
get_client()[DB_NAME]["documents"].distinct(
    "metadata.source",
    {"metadata.client_id": CLIENT_ID,
     "metadata.expires_at": {"$exists": True},   # True = uploads da demo; False = corpus base
     "metadata.nivel_acesso": {"$in": levels}},  # só documentos com algum trecho legível pelo perfil
)
```

**O que faz:** devolve a lista de `source` (nomes de documento) que pertencem a um dos dois workspaces da UI. `scope == "all"` não roda nada, devolve `None` (sem escopo).

**Por que existe:** é a query que implementa a separação das duas abas da tela (`Corpus de referência` vs. `Novo conteúdo`) **sem criar banco, índice ou campo novo** — só reusa o carimbo TTL que já existia para outro motivo (query 4). Cacheado por `(CLIENT_ID, corpus_version, scope, levels)` para não rodar um `distinct` a cada turno de chat.

### 11. `is_protected` — dois `count_documents` para proteger o corpus base

**Onde:** `backend/documents.py::is_protected`.

```python
col.count_documents({"metadata.client_id": CLIENT_ID, "metadata.source": source}, limit=1)
col.count_documents({"metadata.client_id": CLIENT_ID, "metadata.source": source,
                     "metadata.expires_at": {"$exists": True}}, limit=1)
```

**O que faz:** um documento é "protegido" (não removível pela UI) se existir mas **nenhum** de seus chunks tiver `metadata.expires_at` — ou seja, foi ingerido por CLI, não por upload.

**Por que existe:** o `DELETE /api/documents/{source}` precisa devolver 403 para o corpus base do tenant (reingeri-lo custa uma hora de embedding com rate limit da VoyageAI). `limit=1` em ambas as chamadas é intencional — é uma checagem de existência, não uma contagem, então não precisa varrer a coleção inteira.

### 12. Remoção de documento — `delete_many` com segunda trava

**Onde:** `backend/documents.py::delete_document`.

```python
get_client()[DB_NAME]["documents"].delete_many(
    {"metadata.client_id": CLIENT_ID, "metadata.source": source,
     "metadata.expires_at": {"$exists": True}}
)
```

**Por que existe:** mesmo depois de `is_protected` já ter barrado a chamada, o próprio `delete_many` só casa chunks que **têm** `expires_at` — uma segunda trava (defesa em profundidade) para que um documento "misto" nunca consiga levar o corpus base junto.

### 12b. Prontidão do upload — `$searchMeta` + `$vectorSearch`

**Onde:** `backend/documents.py::wait_until_searchable`, chamado por `_run_job` depois do `insert_many`.

```python
# léxico: quantos chunks do documento o text_index já devolve
{"$searchMeta": {"index": "text_index", "compound": {"filter": [
    {"in": {"path": "metadata.client_id", "value": [CLIENT_ID]}},
    {"in": {"path": "metadata.source", "value": [source]}}]},
    "count": {"type": "total"}}}
# vetorial: uma busca restrita ao documento (autoEmbed embeda o texto de um chunk dele)
{"$vectorSearch": {"index": "vector_index", "path": "text", "query": amostra, "model": "voyage-4",
    "numCandidates": 20, "limit": 1,
    "filter": {"$and": [{"metadata.client_id": CLIENT_ID}, {"metadata.source": {"$in": [source]}}]}}}
```

**Por que existe:** os índices de Search e Vector Search sincronizam de forma assíncrona. Logo depois do `insert_many` os chunks existem, mas a consulta ainda não os acha: medido no review de 2026-10-08, ~9 s de recusas "sem evidência" depois de o job dizer `done`. O job agora fica em `phase: indexing` até o léxico contar todos os chunks e o vetorial devolver um; só então vira `done` com `searchable: true`. Passado `UPLOAD_INDEX_WAIT_S` (120 s), termina com `searchable: false` e `phase: indexing_timeout`, e a UI mantém o aviso de que os índices ainda sincronizam. No caminho clássico o vetorial usa o `embedding` gravado no chunk como `queryVector`.

---

## Ingestão (`backend/ingest.py`) — escritas

### 13. `count_documents` — checagem de "já indexado"

**Onde:** `backend/ingest.py::ingest`

```python
collection.count_documents({"metadata.client_id": CLIENT_ID, "metadata.source": source_name})
```

Contagem, reset e checagem de chunk permanente levam `metadata.client_id`: um documento de outro tenant com o mesmo nome nunca é contado nem apagado daqui.

Se > 0 e `reset=False`, levanta `AlreadyIndexedError` (evita reindexar sem intenção). Se `reset=True`, roda um `delete_many({"metadata.source": source_name})` antes de reingerir; numa ingestão com TTL (upload), o filtro ganha `metadata.expires_at: {$exists: true}` e, se existir chunk permanente com o mesmo `source`, a ingestão levanta `ProtectedSourceError` sem apagar nada. O upload já recusa antes (`documents.start_ingestion` → `is_protected`).

### 14. `insert_many` — gravação dos chunks + embeddings

**Onde:** `backend/ingest.py:45` (nativo, `insert_chunks_auto`) e `backend/ingest.py:298` (clássico, `ingest`)

```python
collection.insert_many(docs_to_insert)
```

onde cada documento tem a forma:

```python
{
    "text": "<texto do chunk>",
    "embedding": [0.0123, -0.0456, "... 1024 floats ..."],
    "metadata": {
        "source": "documento-x",       # nome normalizado do arquivo
        "client_id": "tenant-x",       # tenant — gravado em TODO chunk
        "file": "documento-x.pdf",
        "page": 3,
        "chunk_id": 42,
        "nivel_acesso": "publico",     # ou "restrito"
        # "expires_at": <datetime>,    # só presente em upload de demo
    },
}
```

**Por que existe:** inserção **por lote** (batches de 10, pausa de 22s entre lotes — limite de 3 req/min do tier gratuito da VoyageAI), não tudo de uma vez — se o processo cair no meio, o progresso parcial sobrevive no Atlas em vez de se perder. `metadata.client_id` é o campo que sustenta o filtro de isolamento multi-tenant nas queries 5 e 6.

---

## Conversas (`backend/api/`)

### 15. `update_one` upsert — persistir turno de conversa

**Onde:** `backend/api/conversas.py::_save_conversation` (linha 70; `update_one` na 81).

```python
# _conversation_filter(): mesmo _id e tenant ("None" casa conversa legada sem o campo)
flt = {"_id": thread_id, "client_id": {"$in": [CLIENT_ID, None]}}
prev = col.find_one(flt, {"access_level": 1})   # perfil menor não sobrescreve thread restrita
col.update_one(
    flt,
    {"$set": {"client": CLIENT_NAME, "client_id": CLIENT_ID, "access_level": access_level,
              "document": DOCUMENT_TITLE, "messages": messages,
              "updated_at": datetime.now(timezone.utc)}},
    upsert=True,
)
```

Desde 2026-11-12 a conversa leva o tenant e o nível sob o qual foi produzida.

**Por que existe:** persiste o histórico de conversa no mesmo Atlas (não em Redis/outro serviço) para que `GET /api/history/{thread_id}` retome a conversa após reload de página. Falha de escrita aqui é **engolida de propósito** (try/except silencioso, só loga) — um soluço do banco não pode derrubar o chat em andamento; perder o histórico é aceitável, perder a resposta que está sendo gerada não é.

### 16. `find_one` — carregar conversa

**Onde:** `backend/api/conversas.py::_load_conversation` (linha 97).

```python
get_client()[DB_NAME]["conversations"].find_one(
    {"_id": thread_id, "client_id": {"$in": [CLIENT_ID, None]}})
```

Só devolve se o nível concedido pelo token (`auth.can_read`) for maior ou igual ao `access_level` da conversa; conversa sem o campo exige o nível mais alto (falha fechada). Limita ao histórico às últimas `MAX_HISTORY_MESSAGES` (16) mensagens ao devolver.

---

## Verificação de identidade do tenant (`backend/db.py`)

### 17. `find_one` + `insert_one` — write-once, verify-forever

**Onde:** `backend/db.py::verify_tenant_identity` (linha 40; `find_one`/`insert_one` nas ~51-57).

```python
col = get_client()[db_name]["_meta"]
existing = col.find_one({"_id": "tenant_identity"})
# primeiro boot:
col.insert_one({"_id": "tenant_identity", "client_id": client_id})
# boots seguintes: confere existing["client_id"] == client_id, senão aborta o boot
```

**Por que existe:** pega um `MONGO_URI` reaproveitado apontando para o banco de outro tenant (erro operacional plausível: `.env` copiado de outro cliente). Roda no `startup` do FastAPI — se divergir, o processo nem sobe.

---

## Resumo por arquivo (para achar rápido)

| Arquivo | O que tem lá |
|---|---|
| `scripts/setup_db.py` | os 4 índices (vector_index, text_index, updated_at_ttl, uploads_ttl) |
| `backend/agent.py` | `$vectorSearch` + `$search` (recuperação híbrida), RRF, rerank |
| `backend/api/` | outline (`$match`+`$group`), persistência de conversa (`update_one`/`find_one`) |
| `backend/documents.py` | listagem (`$group`+`$facet`), `distinct` de workspace, `count_documents`/`delete_many` de proteção |
| `backend/ingest.py` | `count_documents` de "já indexado", `delete_many` de reset, `insert_many` dos chunks |
| `backend/db.py` | `find_one`/`insert_one` de identidade do tenant |
