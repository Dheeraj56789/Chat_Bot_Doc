# DocuMind MySQL 8.4 Database Schema

Engine: `InnoDB` | Charset: `utf8mb4` | Collation: `utf8mb4_unicode_ci` | Driver: `PyMySQL` | Migrations: `Alembic`

## Tables

1. **`users`**: Stores registered accounts (`id`, `email` unique, `full_name`, Argon2id `password_hash`, `status`, `role`, `last_login_at`, UTC timestamps).
2. **`refresh_tokens`**: Stores SHA-256 hashed refresh tokens (`id`, `user_id` FK, `token_hash` unique, `family_id` indexed, `expires_at`, `revoked_at`, `replaced_by_id`) enabling token rotation and reuse revocation.
3. **`workspaces`**: Per-user isolated workspaces (`id`, `owner_id` FK, `name`, `description`, `chroma_collection_name` unique, `embedding_model`, `embedding_dimensions`, unique `(owner_id, name)`).
4. **`documents`**: Uploaded document metadata and processing state (`id`, `workspace_id` FK, `owner_id` FK, `original_filename`, `stored_filename` unique UUID, `file_extension`, `mime_type`, `file_size_bytes`, `file_sha256`, `page_count`, `chunk_count`, `status` (`UPLOADED|QUEUED|PROCESSING|INDEXING|READY|FAILED|DELETING`), `progress_percent`, `error_message`, `ocr_used`, `current_version`, `embedding_model`, `preview_excerpt`, `extra_metadata` JSON, `indexed_at`).
5. **`document_versions`**: Versioned indexing configuration snapshots (`id`, `document_id` FK, `version_number`, `chunk_size`, `chunk_overlap`, `chunking_strategy`, `embedding_model`, `embedding_dimensions`, `chunk_count`, `is_active`, `config_snapshot` JSON).
6. **`document_chunks`**: Relational mirror of ChromaDB chunks for BM25 hybrid retrieval, previews, and consistency checks (`id`, `document_id` FK, `document_version_id` FK, `workspace_id` FK, `owner_id` FK, `vector_id` unique, `chunk_index`, `content`, `char_count`, `page_number`, `section_heading`, `paragraph_index`, `source_locator`, `embedding_model`, `chunk_metadata` JSON).
7. **`conversations`**: Multi-turn chat sessions (`id`, `workspace_id` FK, `owner_id` FK, `title`, `selected_document_ids` JSON, `summary_context`, `last_message_at`).
8. **`messages`**: User and assistant turns (`id`, `conversation_id` FK, `owner_id` FK, `role`, `content`, `source_citations` JSON, `cited_document_ids` JSON, `model_name`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `insufficient_evidence`, `is_partial`).
9. **`ingestion_jobs`**: Transactional outbox and Celery job tracking (`id`, `document_id` FK, `workspace_id`, `owner_id`, `job_type`, `idempotency_key` unique, `celery_task_id`, `status`, `outbox_dispatched`, `attempts`, `max_attempts`, `error_message`, `started_at`, `completed_at`).
10. **`feedback`**: User ratings per assistant message (`id`, `message_id` FK, `owner_id` FK, `rating` (`helpful|not_helpful`), `comment`, unique `(message_id, owner_id)`).
11. **`audit_logs`**: Security and operational audit trail (`id`, `owner_id` FK `SET NULL`, `action`, `resource_type`, `resource_id`, `ip_address`, `request_id`, `details` JSON, `created_at`).
