# DocuMind — AI-Powered Multi-Document RAG Chatbot

DocuMind is a full-stack, multi-tenant document intelligence platform built with **FastAPI**, **Python 3.12**, **MySQL 8.4**, **ChromaDB**, **Celery + Redis**, **LangChain**, **Google Gemini**, and a **Vanilla HTML5/CSS3/ES6+ SaaS frontend**.

Users can create isolated workspaces, upload PDF (including scanned PDFs via optional Tesseract OCR), DOCX, TXT, and Markdown files, monitor asynchronous ingestion, and ask grounded questions with Server-Sent Events (SSE) streaming and clickable source citations.

---

## Features

- **Genuine Multi-Document RAG Pipeline**: Dense ChromaDB retrieval + optional BM25 keyword retrieval + Reciprocal Rank Fusion (RRF) + Maximal Marginal Relevance (MMR) + optional Cross-Encoder reranking.
- **Strict Grounding & Insufficient-Evidence Guardrail**: Answers are generated exclusively from retrieved document chunks; queries lacking relevant evidence do not invoke the LLM.
- **Verifiable Clickable Citations**: Every grounded answer links inline (`[S1]`, `[S2]`) and in a collapsible source panel directly to document previews at the matching page or section.
- **Multi-Format Extraction**: PyMuPDF (PDF page preservation + empty-page detection + optional Tesseract OCR), `python-docx` (paragraphs, headings, tables without fabricated page numbers), UTF-8 TXT & Markdown.
- **Configurable Chunking & Gemini Embeddings**: LangChain splitters (`recursive`, `sentence`, `markdown`), deterministic vector IDs, `gemini-embedding-2` (with fallback support), batching, exponential backoff, and dimension consistency enforcement.
- **Reliable Background Processing**: Celery + Redis with transactional outbox (`ingestion_jobs`), distributed document locks, idempotency keys, retries, and partial-failure vector rollback.
- **Security Hardening**: Argon2id password hashing, JWT access tokens + rotating refresh tokens in HTTP-only cookies (zero tokens in `localStorage`), double-submit CSRF protection, login rate limiting, magic-byte file verification, UUID file storage, prompt-injection boundaries, and strict per-user ownership isolation.
- **Real-Time Analytics & Evaluation**: MySQL-backed analytics dashboard and a 28-question RAG evaluation suite (`evaluation/evaluate_rag.py`) with optional RAGAS integration.

---

## Technology Stack

- **Backend**: Python 3.12, FastAPI, Pydantic v2, Uvicorn
- **RAG & AI**: LangChain, `langchain-google-genai`, Google Gemini API (`gemini-4-hydrogen` default + configurable fallbacks), Gemini Embedding API (`gemini-embedding-2` default + `gemini-embedding-001` fallback), `rank-bm25`
- **Vector Store**: ChromaDB (separate Docker service via `chromadb.HttpClient`)
- **Database**: MySQL 8.4, SQLAlchemy 2, Alembic, PyMySQL
- **Async Queue**: Celery, Redis
- **Extraction**: PyMuPDF, `python-docx`, Pillow, `pytesseract` (optional Tesseract OCR)
- **Frontend**: HTML5, CSS3, Vanilla JavaScript ES6+ (`fetch` + `ReadableStream` SSE)
- **Testing & Deployment**: Pytest, HTTPX, Docker, Docker Compose

---

## Architecture Diagram

```text
Frontend (HTML5 + CSS3 + ES6+ SSE)
        │  REST / SSE (HTTP-only Cookies + X-CSRF-Token)
        ▼
FastAPI Backend (Auth, Workspaces, Documents, Chat, Analytics)
   ├──► MySQL 8.4 (11 tables via SQLAlchemy 2 + Alembic)
   ├──► ChromaDB (HTTP Client, isolated per-workspace collections)
   └──► Redis + Celery Worker (Transactional Outbox)
           ├── PyMuPDF / python-docx / Tesseract OCR
           ├── LangChain Text Splitters (deterministic chunk IDs)
           └── Gemini Embeddings ──► ChromaDB + MySQL document_chunks
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/RAG_PIPELINE.md](docs/RAG_PIPELINE.md) for detailed diagrams and workflows.

---

## Database Schema

DocuMind uses MySQL 8.4 (`utf8mb4_unicode_ci`) with 11 tables managed by Alembic:
`users`, `refresh_tokens`, `workspaces`, `documents`, `document_versions`, `document_chunks`, `conversations`, `messages`, `ingestion_jobs`, `feedback`, and `audit_logs`.

See [docs/DATABASE_SCHEMA.md](docs/DATABASE_SCHEMA.md) for full table definitions.

---

## Folder Structure

```text
.
├── alembic/                  # Alembic migration environment & revisions
├── app/
│   ├── api/v1/               # Versioned FastAPI routers (auth, workspaces, documents, chat, feedback, analytics)
│   ├── core/                 # Config, logging, exceptions, Argon2/JWT/CSRF security, dependencies
│   ├── db/                   # SQLAlchemy 2 base, engine/session, relational models
│   ├── frontend/             # SaaS UI (index.html, styles.css, api.js, markdown.js, app.js)
│   ├── schemas/              # Pydantic v2 request & response contracts
│   ├── services/             # Auth, storage, extraction, chunking, embeddings, ChromaDB, retrieval, RAG, outbox, analytics
│   ├── workers/              # Celery app & idempotent document ingestion tasks
│   └── main.py               # FastAPI app factory, security middleware, health checks, SPA routes
├── docs/                     # Architecture, RAG pipeline, schema, and API documentation
├── evaluation/               # 28-question ground-truth dataset, sample docs, and evaluation runner
├── tests/                    # Unit, API, extraction, RAG, SSE, isolation, and optional live integration tests
├── .env.example              # Environment configuration template
├── alembic.ini
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

---

## API Endpoints

Interactive OpenAPI/Swagger docs are available at `/api/docs` and `/api/redoc`. See [docs/API_DOCUMENTATION.md](docs/API_DOCUMENTATION.md) for the complete endpoint reference.

---

## Installation & Setup

### 1. Configure Environment Variables

Copy `.env.example` to `.env` and fill in secrets and your Gemini API key:

```bash
cp .env.example .env
```

Key variables:
- `APP_SECRET_KEY`: Strong random signing secret (64+ chars).
- `GEMINI_API_KEY` or `GOOGLE_API_KEY`: Server-side Google Gemini Developer API key.
- `GEMINI_CHAT_MODEL`: Default `gemini-4-hydrogen` (falls back cleanly if unavailable for your key).
- `GEMINI_EMBEDDING_MODEL`: Default `gemini-embedding-2` (or `gemini-embedding-001`).
- `MYSQL_*` / `DATABASE_URL`: MySQL 8.4 connection details.
- `CHROMA_HOST`, `CHROMA_PORT`, `CHROMA_AUTH_TOKEN`: Internal ChromaDB settings.

### 2. Docker Compose Setup (Recommended)

Starts MySQL 8.4, Redis, ChromaDB (isolated on internal Docker network), FastAPI backend (runs `alembic upgrade head` on startup), and Celery worker + beat:

```bash
docker compose up -d --build
```

Verify health:

```bash
curl http://localhost:8000/health/ready
```

Open `http://localhost:8000` in your browser.

### 3. Local Development Execution (Without Docker for App)

1. Create a Python 3.12 virtual environment and install dependencies:
   ```bash
   uv venv --python 3.12 .venv
   .\.venv\Scripts\activate      # Windows PowerShell
   pip install -e ".[dev]"
   ```
2. Ensure MySQL 8.4, Redis, and ChromaDB are running and `.env` points to them.
3. Run Alembic migrations:
   ```bash
   alembic upgrade head
   ```
4. Start FastAPI and Celery in separate terminals:
   ```bash
   uvicorn app.main:app --reload --port 8000
   celery -A app.workers.celery_app worker --beat --loglevel=info
   ```

---

## Testing

Run offline unit, API, extraction, chunking, RAG, citation, SSE streaming, and multi-user isolation tests (using mocked provider responses):

```bash
pytest -v -m "not integration and not live_gemini"
```

Run external integration and live Gemini API smoke tests (requires configured MySQL/ChromaDB and `GEMINI_API_KEY`):

```bash
pytest -v -m "integration or live_gemini"
```

---

## RAG Evaluation

Run the 28-question RAG evaluation script in offline mode:

```bash
python -m evaluation.evaluate_rag --mode offline --top-k 4
```

Run live Gemini evaluation (requires `GEMINI_API_KEY` and running ChromaDB):

```bash
python -m evaluation.evaluate_rag --mode live --top-k 4
```

To enable optional RAGAS metrics (`pip install -e ".[eval]"`):

```bash
python -m evaluation.evaluate_rag --mode live --use-ragas
```

---

## Security Considerations

- Never expose `GEMINI_API_KEY` or `GOOGLE_API_KEY` in client code.
- Keep ChromaDB strictly on the internal Docker network with token authentication (`CHROMA_AUTH_TOKEN`).
- Set `COOKIE_SECURE=true` and restrict `CORS_ORIGINS` to your production domain behind TLS.
- Do not mount or serve the `UPLOAD_DIRECTORY` directly via a web server.

---

## Screenshots

_Add screenshots of your running DocuMind deployment here after starting the application locally or via Docker Compose._

---

## Future Enhancements

- Streaming token usage breakdown per workspace and billing export
- Webhook notifications for batch document ingestion completion
- Additional parsers (HTML, CSV, PPTX) and multi-language OCR packs
