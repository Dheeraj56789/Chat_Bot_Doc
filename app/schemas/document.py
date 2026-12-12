"""Document management, ingestion status, and preview schemas."""

from datetime import datetime

from pydantic import BaseModel, Field


class DocumentResponse(BaseModel):
    id: str
    workspace_id: str
    original_filename: str
    file_extension: str
    mime_type: str
    file_size_bytes: int
    page_count: int | None = None
    chunk_count: int
    status: str
    progress_percent: int
    error_message: str | None = None
    ocr_used: bool
    current_version: int
    embedding_model: str | None = None
    preview_excerpt: str | None = None
    indexed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class DocumentUploadResult(BaseModel):
    uploaded: list[DocumentResponse]
    duplicates: list[dict] = Field(default_factory=list)


class DocumentStatusResponse(BaseModel):
    id: str
    workspace_id: str
    status: str
    progress_percent: int
    chunk_count: int
    page_count: int | None = None
    error_message: str | None = None
    ocr_used: bool
    embedding_model: str | None = None
    updated_at: datetime


class DocumentReindexRequest(BaseModel):
    chunk_size: int | None = Field(default=None, ge=100, le=8000)
    chunk_overlap: int | None = Field(default=None, ge=0, le=2000)
    chunking_strategy: str | None = Field(default=None, pattern="^(recursive|sentence|markdown)$")


class DocumentChunkPreview(BaseModel):
    id: str
    chunk_index: int
    content: str
    page_number: int | None = None
    section_heading: str | None = None
    paragraph_index: int | None = None
    source_locator: str


class DocumentPreviewResponse(BaseModel):
    document: DocumentResponse
    chunks: list[DocumentChunkPreview]
    total_chunks: int
