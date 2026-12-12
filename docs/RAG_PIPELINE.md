# DocuMind RAG Pipeline Specification

## 1. Document Extraction

| Format | Extractor | Metadata Preserved | Special Handling |
| --- | --- | --- | --- |
| PDF | PyMuPDF (`fitz`) | `page_number`, `section_heading`, `source_locator` | Empty-page detection, scanned-PDF detection, optional Tesseract OCR at 220 DPI |
| DOCX | `python-docx` | `section_heading`, `paragraph_index`, `source_locator` | Extracts paragraphs, headings, and tables; never fabricates page numbers |
| TXT | Python UTF-8 reader | `paragraph_index`, `source_locator` | Graceful CP1252 / Latin-1 decoding fallback |
| MD | Python UTF-8 reader | `section_heading`, `paragraph_index`, `source_locator` | Tracks Markdown `#` headings across blocks |

## 2. Configurable Text Chunking

Implemented via `app/services/chunking_service.py` using LangChain text splitters:
- **Strategies**: `recursive` (default, paragraph/sentence boundaries), `sentence`, `markdown`.
- **Defaults**: `CHUNK_SIZE=1000`, `CHUNK_OVERLAP=150`.
- **Deterministic Vector IDs**: `sha256(f"{document_id}:v{version}:{chunk_index}:{content_hash}")[:40]` prevents duplicate vector entries on retries or reprocessing.

## 3. Gemini Embedding Integration

Implemented via `app/services/embedding_service.py`:
- Default model: `gemini-embedding-2` (configurable via `GEMINI_EMBEDDING_MODEL`, compatible fallback `gemini-embedding-001`).
- Capability inspection via `google.genai.Client.models.list()` before selecting `RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY` task types.
- Batch embedding (`batch_size=32`) with exponential backoff retries (`tenacity`) on HTTP 429 / 5xx transient errors.
- Dimension consistency guard: every workspace records `embedding_model` and `embedding_dimensions` so incompatible embedding dimensions cannot be mixed in the same Chroma collection.

## 4. Hybrid Retrieval & Reranking

Implemented via `app/services/retrieval_service.py`:
1. Resolve authorized `READY` documents owned by `current_user` in `workspace_id` (optionally filtered by `selected_document_ids`).
2. **Dense Search**: Query ChromaDB (`ChromaVectorService.query_similar`) with strict `owner_id`, `workspace_id`, and `document_id` `$in` filter.
3. **Keyword Search (`HYBRID_RETRIEVAL_ENABLED=true`)**: Run `BM25Okapi` over relational `document_chunks` belonging to the authorized documents.
4. **Reciprocal Rank Fusion (RRF)**: Fuse dense and BM25 rankings (`k=60`) into unified relevance scores.
5. **Optional Reranking (`RERANKER_ENABLED=true`)**: Score candidate passages using a Cross-Encoder (`cross-encoder/ms-marco-MiniLM-L-6-v2`) when `sentence-transformers` is installed, or lexical-semantic fallback.
6. **MMR Diversification (`RETRIEVAL_USE_MMR=true`)**: Select diverse top-K passages across documents.
7. **Insufficient-Evidence Guardrail**: If no passage meets `RETRIEVAL_MIN_RELEVANCE` (default `0.28`), Gemini is **not** called and an explicit insufficient-evidence response is returned.

## 5. Grounded Generation & SSE Streaming

Implemented via `app/services/rag_service.py` and `app/api/v1/chat.py`:
- Resolves `GEMINI_CHAT_MODEL` (default `gemini-4-hydrogen`) with configured fallbacks (`gemini-2.5-flash`, `gemini-2.0-flash`, `gemini-1.5-flash`).
- Supports `qa`, `summarize`, `compare`, `key_points`, `definitions`, `faqs`, `explain`, and `evidence` task modes.
- Streams SSE events (`metadata`, `token`, `done`, `error`) and saves partial assistant messages (`is_partial=True`) safely if the client disconnects.
