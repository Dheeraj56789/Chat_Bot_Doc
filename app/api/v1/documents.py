"""Document upload, listing, search, status, preview, reindex, and deletion endpoints."""

import logging
import math

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, get_owned_document
from app.core.exceptions import DocuMindError, ExternalServiceError, ResourceNotFoundError
from app.db.base import new_uuid
from app.db.models import (
    Document,
    DocumentChunk,
    DocumentStatus,
    IngestionJob,
    IngestionStatus,
    User,
    Workspace,
)
from app.db.session import get_db
from app.schemas.common import MessageResponse, PaginatedResponse
from app.schemas.document import (
    DocumentChunkPreview,
    DocumentPreviewResponse,
    DocumentReindexRequest,
    DocumentResponse,
    DocumentStatusResponse,
    DocumentUploadResult,
)
from app.services.audit import record_audit_log
from app.services.outbox_service import dispatch_ingestion_job
from app.services.storage_service import delete_stored_file, save_validated_upload
from app.services.vector_service import ChromaVectorService

router = APIRouter(prefix="/documents", tags=["Documents"])
logger = logging.getLogger(__name__)


@router.post("/upload", response_model=DocumentUploadResult, status_code=status.HTTP_202_ACCEPTED)
async def upload_documents(
    request: Request,
    workspace_id: str = Form(...),
    files: list[UploadFile] = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> DocumentUploadResult:
    """Upload one or more documents into an owned workspace and queue async Celery ingestion."""
    workspace = db.scalar(
        select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.owner_id == current_user.id,
        )
    )
    if workspace is None:
        raise ResourceNotFoundError("Workspace not found.")

    if not files:
        raise DocuMindError("At least one file must be uploaded.", status_code=400)

    uploaded_docs: list[Document] = []
    duplicates: list[dict] = []
    created_jobs: list[IngestionJob] = []
    newly_saved_files: list[str] = []

    try:
        for upload in files:
            validated = await save_validated_upload(upload)
            newly_saved_files.append(validated.stored_filename)
            existing = db.scalar(
                select(Document).where(
                    Document.workspace_id == workspace.id,
                    Document.owner_id == current_user.id,
                    Document.file_sha256 == validated.file_sha256,
                    Document.status != DocumentStatus.DELETING,
                )
            )
            if existing is not None:
                delete_stored_file(validated.stored_filename)
                newly_saved_files.remove(validated.stored_filename)
                duplicates.append(
                    {
                        "filename": validated.original_filename,
                        "existing_document_id": existing.id,
                        "existing_filename": existing.original_filename,
                        "status": existing.status.value,
                    }
                )
                continue

            doc_id = new_uuid()
            doc = Document(
                id=doc_id,
                workspace_id=workspace.id,
                owner_id=current_user.id,
                original_filename=validated.original_filename,
                stored_filename=validated.stored_filename,
                file_extension=validated.file_extension,
                mime_type=validated.mime_type,
                file_size_bytes=validated.file_size_bytes,
                file_sha256=validated.file_sha256,
                status=DocumentStatus.UPLOADED,
                progress_percent=0,
            )
            job = IngestionJob(
                id=new_uuid(),
                document_id=doc_id,
                workspace_id=workspace.id,
                owner_id=current_user.id,
                job_type="ingest",
                idempotency_key=f"ingest:{doc_id}:v1",
                status=IngestionStatus.PENDING,
                outbox_dispatched=False,
            )
            db.add(doc)
            db.add(job)
            record_audit_log(
                db,
                action="document.uploaded",
                resource_type="document",
                owner_id=current_user.id,
                resource_id=doc_id,
                ip_address=request.client.host if request.client else None,
                details={
                    "filename": validated.original_filename,
                    "workspace_id": workspace.id,
                    "size_bytes": validated.file_size_bytes,
                },
            )
            uploaded_docs.append(doc)
            created_jobs.append(job)

        db.commit()
    except Exception:
        db.rollback()
        for stored_name in newly_saved_files:
            delete_stored_file(stored_name)
        raise
    for doc in uploaded_docs:
        db.refresh(doc)

    # Dispatch after DB commit using transactional outbox pattern
    for job in created_jobs:
        dispatch_ingestion_job(db, job)

    for doc in uploaded_docs:
        db.refresh(doc)

    return DocumentUploadResult(
        uploaded=[DocumentResponse.model_validate(d) for d in uploaded_docs],
        duplicates=duplicates,
    )


@router.get("", response_model=PaginatedResponse[DocumentResponse])
def list_documents(
    workspace_id: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    status_filter: str | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[DocumentResponse]:
    """List or search documents owned by the authenticated user."""
    conditions = [Document.owner_id == current_user.id]
    if workspace_id:
        conditions.append(Document.workspace_id == workspace_id)
    if q:
        conditions.append(Document.original_filename.ilike(f"%{q.strip()}%"))
    if status_filter:
        try:
            conditions.append(Document.status == DocumentStatus(status_filter.upper()))
        except ValueError as exc:
            raise DocuMindError("Invalid document status filter.", status_code=400) from exc

    total = db.scalar(select(func.count(Document.id)).where(*conditions)) or 0
    rows = db.scalars(
        select(Document)
        .where(*conditions)
        .order_by(Document.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    return PaginatedResponse(
        items=[DocumentResponse.model_validate(d) for d in rows],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=math.ceil(total / page_size) if total else 0,
    )


@router.get("/{document_id}", response_model=DocumentResponse)
def get_document(document: Document = Depends(get_owned_document)) -> DocumentResponse:
    """Get metadata for a single owned document."""
    return DocumentResponse.model_validate(document)


@router.get("/{document_id}/preview", response_model=DocumentPreviewResponse)
def preview_document(
    page: int | None = Query(default=None, ge=1),
    chunk_index: int | None = Query(default=None, ge=0),
    locator: str | None = Query(default=None, max_length=255),
    limit: int = Query(default=40, ge=1, le=200),
    document: Document = Depends(get_owned_document),
    db: Session = Depends(get_db),
) -> DocumentPreviewResponse:
    """Return authorized document text chunks for preview and citation inspection."""
    conditions = [
        DocumentChunk.document_id == document.id,
        DocumentChunk.owner_id == document.owner_id,
    ]
    if page is not None:
        conditions.append(DocumentChunk.page_number == page)
    if chunk_index is not None:
        conditions.append(DocumentChunk.chunk_index == chunk_index)
    if locator:
        conditions.append(DocumentChunk.source_locator.ilike(f"%{locator.strip()}%"))

    chunks = db.scalars(
        select(DocumentChunk)
        .where(*conditions)
        .order_by(DocumentChunk.chunk_index.asc())
        .limit(limit)
    ).all()

    return DocumentPreviewResponse(
        document=DocumentResponse.model_validate(document),
        chunks=[
            DocumentChunkPreview(
                id=c.id,
                chunk_index=c.chunk_index,
                content=c.content,
                page_number=c.page_number,
                section_heading=c.section_heading,
                paragraph_index=c.paragraph_index,
                source_locator=c.source_locator,
            )
            for c in chunks
        ],
        total_chunks=document.chunk_count,
    )


@router.get("/{document_id}/status", response_model=DocumentStatusResponse)
def get_document_status(
    document: Document = Depends(get_owned_document),
) -> DocumentStatusResponse:
    """Return live ingestion progress and status for polling."""
    return DocumentStatusResponse(
        id=document.id,
        workspace_id=document.workspace_id,
        status=document.status.value,
        progress_percent=document.progress_percent,
        chunk_count=document.chunk_count,
        page_count=document.page_count,
        error_message=document.error_message,
        ocr_used=document.ocr_used,
        embedding_model=document.embedding_model,
        updated_at=document.updated_at,
    )


@router.post("/{document_id}/reindex", response_model=DocumentStatusResponse)
def reindex_document(
    request: Request,
    payload: DocumentReindexRequest | None = None,
    document: Document = Depends(get_owned_document),
    db: Session = Depends(get_db),
) -> DocumentStatusResponse:
    """Queue controlled reprocessing/re-indexing of an existing document."""
    if document.status in {
        DocumentStatus.PROCESSING,
        DocumentStatus.INDEXING,
        DocumentStatus.DELETING,
    }:
        raise DocuMindError(
            "Document is currently being processed or deleted.", status_code=409
        )

    next_ver = document.current_version + 1
    job = IngestionJob(
        id=new_uuid(),
        document_id=document.id,
        workspace_id=document.workspace_id,
        owner_id=document.owner_id,
        job_type="reindex",
        idempotency_key=f"reindex:{document.id}:v{next_ver}:{new_uuid()[:8]}",
        status=IngestionStatus.PENDING,
        outbox_dispatched=False,
    )
    document.status = DocumentStatus.QUEUED
    document.progress_percent = 5
    document.error_message = None
    db.add(job)
    record_audit_log(
        db,
        action="document.reindex_requested",
        resource_type="document",
        owner_id=document.owner_id,
        resource_id=document.id,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()

    overrides = payload.model_dump(exclude_none=True) if payload else None
    dispatch_ingestion_job(db, job, config_overrides=overrides)

    db.refresh(document)
    return get_document_status(document)


@router.delete("/{document_id}", response_model=MessageResponse)
def delete_document(
    request: Request,
    document: Document = Depends(get_owned_document),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Mark document deleting, remove vectors from ChromaDB, remove private file, and delete DB record."""
    workspace = db.scalar(select(Workspace).where(Workspace.id == document.workspace_id))
    collection_name = workspace.chroma_collection_name if workspace else None
    stored_filename = document.stored_filename
    doc_id = document.id
    ws_id = document.workspace_id
    owner_id = document.owner_id

    document.status = DocumentStatus.DELETING
    db.commit()

    if collection_name:
        try:
            ChromaVectorService().delete_document_vectors(
                collection_name=collection_name,
                document_id=doc_id,
                owner_id=owner_id,
                workspace_id=ws_id,
            )
        except Exception as exc:
            logger.error("Failed deleting vectors before DB removal for doc=%s: %s", doc_id, exc)
            raise ExternalServiceError(
                "Vector database unavailable; document deletion aborted to preserve index consistency."
            ) from exc

    delete_stored_file(stored_filename)
    db.delete(document)
    record_audit_log(
        db,
        action="document.deleted",
        resource_type="document",
        owner_id=owner_id,
        resource_id=doc_id,
        ip_address=request.client.host if request.client else None,
        details={"workspace_id": ws_id},
    )
    db.commit()
    return MessageResponse(message="Document deleted successfully.")
