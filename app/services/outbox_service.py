"""Transactional outbox dispatcher for reliable Celery document ingestion."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Document, DocumentStatus, IngestionJob, IngestionStatus

logger = logging.getLogger(__name__)


def dispatch_ingestion_job(
    db: Session,
    job: IngestionJob,
    config_overrides: dict | None = None,
) -> bool:
    """Attempt to enqueue an outbox IngestionJob onto Celery; return True if dispatched."""
    try:
        from app.workers.tasks import process_document_task

        async_result = process_document_task.delay(job.id, config_overrides)
        job.celery_task_id = async_result.id
        job.outbox_dispatched = True
        job.status = IngestionStatus.DISPATCHED
        doc = db.scalar(select(Document).where(Document.id == job.document_id))
        if doc is not None and doc.status == DocumentStatus.UPLOADED:
            doc.status = DocumentStatus.QUEUED
            doc.progress_percent = 5
        db.commit()
        return True
    except Exception as exc:
        logger.warning(
            "Celery dispatch deferred via outbox for job=%s: %s", job.id, exc
        )
        db.rollback()
        return False


def flush_pending_outbox(db: Session, limit: int = 25) -> int:
    """Sweep undispatched PENDING ingestion jobs and enqueue them onto Celery."""
    pending = db.scalars(
        select(IngestionJob)
        .where(
            IngestionJob.outbox_dispatched.is_(False),
            IngestionJob.status == IngestionStatus.PENDING,
        )
        .order_by(IngestionJob.created_at.asc())
        .limit(limit)
    ).all()

    dispatched_count = 0
    for job in pending:
        if dispatch_ingestion_job(db, job):
            dispatched_count += 1
    return dispatched_count
