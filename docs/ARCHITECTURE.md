# DocuMind Architecture

## System Overview

DocuMind is a multi-tenant, multi-document Retrieval-Augmented Generation (RAG) platform engineered with strict separation between web serving, asynchronous document ingestion, relational metadata persistence, and vector indexing.

```text
+-------------------------------------------------------------------------+
|                        Browser Client (Vanilla JS ES6+)                 |
|  HTML5 + CSS3 + Safe DOM Markdown Renderer + ReadableStream SSE Client  |
+------------------------------------+------------------------------------+
                                     | HTTPS / REST / SSE (HTTP-Only Cookies + CSRF)
                                     v
+-------------------------------------------------------------------------+
|                         FastAPI Backend (Python 3.12)                   |
|  - Security Middleware (Request-ID, CORS, CSP, X-Frame-Options)         |
|  - Auth Service (Argon2id, JWT Access, Refresh Token Rotation)          |
|  - Workspace & Document APIs (Magic-byte validation, SHA-256 dedup)     |
|  - Retrieval Service (ChromaDB Dense + BM25 + RRF + MMR + Reranker)     |
|  - RAG Service (LangChain + Gemini Chat + Prompt-Injection Guardrails)  |
+-----------+------------------------+------------------------+-----------+
            |                        |                        |
            v                        v                        v
+-------------------+    +-----------------------+    +-------------------+
|     MySQL 8.4     |    |     Redis + Celery    |    |     ChromaDB      |
|  11 InnoDB Tables |    |  Async Ingestion Jobs |    |  Internal Network |
|  (utf8mb4, ACID)  |    |  Transactional Outbox |    |  Token-Protected  |
+-------------------+    +-----------+-----------+    +-------------------+
                                     |
                                     v
                     +-------------------------------+
                     |  PyMuPDF / python-docx / OCR  |
                     |  LangChain Text Splitters     |
                     |  Gemini Embeddings API        |
                     +-------------------------------+
```

## Key Architectural Principles

1. **Non-Blocking Document Ingestion**: Uploads validate file signatures, write to UUID-named private storage, persist `Document` + `IngestionJob` in a single MySQL transaction (Transactional Outbox), and dispatch Celery tasks asynchronously.
2. **Defense-in-Depth Tenant Isolation**: Every workspace maps to its own ChromaDB collection (`documind_ws_<id>`), every vector carries `owner_id`, `workspace_id`, and `document_id`, ChromaDB queries apply strict `$and` metadata filters, and post-retrieval verification rejects any mismatched chunk.
3. **Untrusted Document Boundary**: Retrieved passages are wrapped inside `<retrieved_documents_untrusted_data>` tags, and system instructions prohibit executing embedded commands or fabricating citations.
4. **No LocalStorage Token Exposure**: Access and refresh tokens reside exclusively in `HttpOnly` cookies paired with double-submit `X-CSRF-Token` validation.
