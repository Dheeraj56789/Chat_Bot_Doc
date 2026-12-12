"""Celery application instance configured with Redis broker and result backend."""

from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "documind",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.workers.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_reject_on_worker_lost=True,
    beat_schedule={
        "sweep-ingestion-outbox": {
            "task": "app.workers.tasks.sweep_outbox_task",
            "schedule": 15.0,
        }
    },
)
