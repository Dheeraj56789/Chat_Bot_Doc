# DocuMind API Documentation

Interactive OpenAPI/Swagger documentation is served at `/api/docs` and ReDoc at `/api/redoc` when the backend is running.

All state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) authenticated via HTTP-only cookies must include the `X-CSRF-Token` header matching the `documind_csrf_token` cookie.

## Health Endpoints
- `GET /health/live` — Liveness probe returning `{"status": "alive", "service": "documind"}`.
- `GET /health/ready` — Readiness probe verifying MySQL, Redis, and ChromaDB connectivity.

## Authentication (`/api/v1/auth`)
- `POST /api/v1/auth/register` — Register a new user and provision a default workspace.
- `POST /api/v1/auth/login` — Authenticate with rate limiting; sets HTTP-only access/refresh cookies and CSRF cookie.
- `POST /api/v1/auth/refresh` — Rotate refresh token cookie and issue a fresh access cookie.
- `POST /api/v1/auth/logout` — Revoke refresh token and clear session cookies.
- `GET /api/v1/auth/me` — Fetch authenticated user profile.
- `PATCH /api/v1/auth/me` — Update profile full name.
- `POST /api/v1/auth/change-password` — Verify current password, update Argon2 hash, and revoke active sessions.

## Workspaces (`/api/v1/workspaces`)
- `POST /api/v1/workspaces` — Create a workspace.
- `GET /api/v1/workspaces` — List owned workspaces (paginated).
- `GET /api/v1/workspaces/{workspace_id}` — Fetch single owned workspace.
- `PUT /api/v1/workspaces/{workspace_id}` — Update workspace name/description.
- `DELETE /api/v1/workspaces/{workspace_id}` — Delete workspace, stored files, and Chroma collection.

## Documents (`/api/v1/documents`)
- `POST /api/v1/documents/upload` — Multipart upload (`workspace_id`, `files`) with magic-byte validation, SHA-256 duplicate detection, and outbox Celery dispatch (`202 Accepted`).
- `GET /api/v1/documents` — List/search documents (`workspace_id`, `q`, `status`, `page`, `page_size`).
- `GET /api/v1/documents/{document_id}` — Get document metadata.
- `GET /api/v1/documents/{document_id}/preview` — Preview authorized extracted chunks (`page`, `chunk_index`, `locator`, `limit`).
- `GET /api/v1/documents/{document_id}/status` — Poll ingestion progress (`UPLOADED` -> `QUEUED` -> `PROCESSING` -> `INDEXING` -> `READY`/`FAILED`).
- `POST /api/v1/documents/{document_id}/reindex` — Queue reprocessing with optional chunk size/overlap/strategy overrides.
- `DELETE /api/v1/documents/{document_id}` — Delete document vectors, stored file, and DB record.

## Chat & Conversations (`/api/v1/chat`, `/api/v1/conversations`)
- `POST /api/v1/chat` — Synchronous grounded RAG chat returning answer and `SourceCitation` list.
- `POST /api/v1/chat/stream` — Server-Sent Events (`text/event-stream`) streaming `metadata`, `token`, `done`, and `error` events.
- `GET /api/v1/conversations` — Search and list owned conversations (paginated).
- `GET /api/v1/conversations/{conversation_id}` — Fetch conversation message history and citations.
- `GET /api/v1/conversations/{conversation_id}/export` — Export conversation as `markdown` or `json`.
- `PATCH /api/v1/conversations/{conversation_id}` — Rename conversation, update selected documents, or clear messages.
- `DELETE /api/v1/conversations/{conversation_id}` — Delete conversation and messages.

## Feedback & Analytics
- `POST /api/v1/feedback` — Submit `helpful` or `not_helpful` rating on an assistant message.
- `GET /api/v1/analytics/dashboard` — Fetch real MySQL-backed document, chunk, conversation, processing history, and activity metrics.
