"""Real-time analytics service backed exclusively by MySQL records."""

from collections import Counter

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    AuditLog,
    Conversation,
    Document,
    DocumentChunk,
    DocumentStatus,
    IngestionJob,
    Message,
    MessageRole,
    Workspace,
)
from app.schemas.analytics import (
    AnalyticsDashboardResponse,
    MostUsedDocumentItem,
    ProcessingHistoryItem,
    RecentActivityItem,
    WorkspaceStatItem,
)


def compute_dashboard_analytics(db: Session, *, owner_id: str) -> AnalyticsDashboardResponse:
    """Aggregate real metrics for the authenticated user across MySQL tables."""
    total_documents = db.scalar(
        select(func.count(Document.id)).where(Document.owner_id == owner_id)
    ) or 0
    ready_documents = db.scalar(
        select(func.count(Document.id)).where(
            Document.owner_id == owner_id,
            Document.status == DocumentStatus.READY,
        )
    ) or 0
    processing_documents = db.scalar(
        select(func.count(Document.id)).where(
            Document.owner_id == owner_id,
            Document.status.in_(
                [
                    DocumentStatus.UPLOADED,
                    DocumentStatus.QUEUED,
                    DocumentStatus.PROCESSING,
                    DocumentStatus.INDEXING,
                ]
            ),
        )
    ) or 0
    failed_documents = db.scalar(
        select(func.count(Document.id)).where(
            Document.owner_id == owner_id,
            Document.status == DocumentStatus.FAILED,
        )
    ) or 0

    total_chunks = db.scalar(
        select(func.count(DocumentChunk.id)).where(DocumentChunk.owner_id == owner_id)
    ) or 0
    total_conversations = db.scalar(
        select(func.count(Conversation.id)).where(Conversation.owner_id == owner_id)
    ) or 0
    total_questions = db.scalar(
        select(func.count(Message.id)).where(
            Message.owner_id == owner_id,
            Message.role == MessageRole.USER,
        )
    ) or 0

    # Most used documents based on real assistant cited_document_ids
    citation_counter: Counter[str] = Counter()
    cited_rows = db.scalars(
        select(Message.cited_document_ids).where(
            Message.owner_id == owner_id,
            Message.role == MessageRole.ASSISTANT,
            Message.cited_document_ids.is_not(None),
        )
    ).all()
    for doc_id_list in cited_rows:
        if isinstance(doc_id_list, list):
            for doc_id in doc_id_list:
                if isinstance(doc_id, str):
                    citation_counter[doc_id] += 1

    most_used_documents: list[MostUsedDocumentItem] = []
    if citation_counter:
        top_ids = [doc_id for doc_id, _ in citation_counter.most_common(8)]
        docs = db.scalars(
            select(Document).where(Document.owner_id == owner_id, Document.id.in_(top_ids))
        ).all()
        doc_map = {d.id: d for d in docs}
        for doc_id, count in citation_counter.most_common(8):
            doc = doc_map.get(doc_id)
            if doc:
                most_used_documents.append(
                    MostUsedDocumentItem(
                        document_id=doc.id,
                        filename=doc.original_filename,
                        workspace_id=doc.workspace_id,
                        citation_count=count,
                    )
                )

    # Recent activity from audit_logs
    activity_rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.owner_id == owner_id)
        .order_by(AuditLog.created_at.desc())
        .limit(15)
    ).all()
    recent_activity = [
        RecentActivityItem(
            id=row.id,
            action=row.action,
            resource_type=row.resource_type,
            resource_id=row.resource_id,
            created_at=row.created_at,
            details=row.details,
        )
        for row in activity_rows
    ]

    # Document processing history from ingestion_jobs joined with documents
    job_rows = db.execute(
        select(IngestionJob, Document.original_filename)
        .join(Document, IngestionJob.document_id == Document.id)
        .where(IngestionJob.owner_id == owner_id)
        .order_by(IngestionJob.created_at.desc())
        .limit(15)
    ).all()
    processing_history = [
        ProcessingHistoryItem(
            job_id=job.id,
            document_id=job.document_id,
            filename=fname,
            status=job.status.value,
            job_type=job.job_type,
            attempts=job.attempts,
            error_message=job.error_message,
            created_at=job.created_at,
            completed_at=job.completed_at,
        )
        for job, fname in job_rows
    ]

    # Workspace statistics
    workspaces = db.scalars(
        select(Workspace).where(Workspace.owner_id == owner_id).order_by(Workspace.created_at.desc())
    ).all()
    workspace_stats: list[WorkspaceStatItem] = []
    for ws in workspaces:
        doc_count = db.scalar(
            select(func.count(Document.id)).where(Document.workspace_id == ws.id)
        ) or 0
        ready_count = db.scalar(
            select(func.count(Document.id)).where(
                Document.workspace_id == ws.id,
                Document.status == DocumentStatus.READY,
            )
        ) or 0
        chunk_count = db.scalar(
            select(func.count(DocumentChunk.id)).where(DocumentChunk.workspace_id == ws.id)
        ) or 0
        conv_count = db.scalar(
            select(func.count(Conversation.id)).where(Conversation.workspace_id == ws.id)
        ) or 0
        workspace_stats.append(
            WorkspaceStatItem(
                workspace_id=ws.id,
                name=ws.name,
                document_count=doc_count,
                ready_documents=ready_count,
                chunk_count=chunk_count,
                conversation_count=conv_count,
            )
        )

    return AnalyticsDashboardResponse(
        total_documents=total_documents,
        ready_documents=ready_documents,
        processing_documents=processing_documents,
        failed_documents=failed_documents,
        total_chunks=total_chunks,
        total_conversations=total_conversations,
        total_questions=total_questions,
        most_used_documents=most_used_documents,
        recent_activity=recent_activity,
        processing_history=processing_history,
        workspace_stats=workspace_stats,
    )
