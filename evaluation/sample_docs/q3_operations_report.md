# Q3 Engineering & Operations Report

## Infrastructure Reliability
During Q3, the FastAPI backend achieved 99.94% uptime across 1.8 million API requests.
MySQL 8.4 handled all relational metadata, audit logs, and conversation history with utf8mb4 encoding.
Celery workers backed by Redis processed 42,500 asynchronous document ingestion jobs using a transactional outbox pattern so no uploaded document was stranded.

## Storage and Limits
Maximum document upload size is configured to 25 MB per file and 250 pages per PDF.
Scanned image-only PDFs automatically trigger optional Tesseract OCR at 220 DPI when OCR_ENABLED is true.
All uploaded files are saved under generated UUID filenames inside a private storage directory to prevent path traversal attacks.
