"""Additional retrieval, reranking, partial failure rollback, and workspace lifecycle tests."""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker
import pytest

from app.db.models import Document, DocumentStatus, DocumentVersion, IngestionJob
from app.services.vector_service import ChromaVectorService
from app.workers.tasks import run_ingestion_pipeline
from tests.conftest import FakeChromaClient, FakeEmbeddingService


def test_partial_indexing_failure_rolls_back_vectors_and_marks_failed(
    client: TestClient,
    test_db: sessionmaker,
    fake_chroma: FakeChromaClient,
    monkeypatch: pytest.MonkeyPatch,
):
    client.post(
        "/api/v1/auth/register",
        json={"email": "rollback@example.com", "full_name": "RB", "password": "Password123!"},
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "rollback@example.com", "password": "Password123!"},
    )
    csrf = login.json()["csrf_token"]
    ws_id = client.get("/api/v1/workspaces").json()["items"][0]["id"]

    up = client.post(
        "/api/v1/documents/upload",
        headers={"X-CSRF-Token": csrf},
        data={"workspace_id": ws_id},
        files=[("files", ("doc.txt", b"Some valid text content for rollback testing.", "text/plain"))],
    )
    doc_id = up.json()["uploaded"][0]["id"]

    vec_svc = ChromaVectorService(client=fake_chroma)

    def _fail_consistency(**kwargs):
        return {
            "document_id": doc_id,
            "expected_chunks": 1,
            "chroma_vectors": 0,
            "consistent": False,
        }

    monkeypatch.setattr(vec_svc, "check_document_consistency", _fail_consistency)

    with test_db() as db:
        job = db.scalar(select(IngestionJob).where(IngestionJob.document_id == doc_id))
        assert job is not None
        with pytest.raises(Exception):
            run_ingestion_pipeline(
                db,
                job.id,
                embedding_service=FakeEmbeddingService(),
                vector_service=vec_svc,
            )

    status_resp = client.get(f"/api/v1/documents/{doc_id}/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "FAILED"
    assert "mismatch" in (status_resp.json()["error_message"] or "").lower()


def test_reindex_creates_new_version_and_reranker_works(
    client: TestClient,
    test_db: sessionmaker,
    fake_chroma: FakeChromaClient,
):
    client.post(
        "/api/v1/auth/register",
        json={"email": "reindex@example.com", "full_name": "RI", "password": "Password123!"},
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "reindex@example.com", "password": "Password123!"},
    )
    csrf = login.json()["csrf_token"]
    ws_id = client.get("/api/v1/workspaces").json()["items"][0]["id"]

    up = client.post(
        "/api/v1/documents/upload",
        headers={"X-CSRF-Token": csrf},
        data={"workspace_id": ws_id},
        files=[
            (
                "files",
                (
                    "manual.md",
                    b"# Telemetry\n\nDocuMind records chunk versions and supports reranking.\n\n" * 6,
                    "text/markdown",
                ),
            )
        ],
    )
    doc_id = up.json()["uploaded"][0]["id"]

    with test_db() as db:
        job1 = db.scalar(select(IngestionJob).where(IngestionJob.document_id == doc_id))
        run_ingestion_pipeline(
            db,
            job1.id,
            embedding_service=FakeEmbeddingService(),
            vector_service=ChromaVectorService(client=fake_chroma),
        )

    re_resp = client.post(
        f"/api/v1/documents/{doc_id}/reindex",
        headers={"X-CSRF-Token": csrf},
        json={"chunk_size": 250, "chunk_overlap": 40, "chunking_strategy": "sentence"},
    )
    assert re_resp.status_code == 200

    with test_db() as db:
        job2 = db.scalars(
            select(IngestionJob)
            .where(IngestionJob.document_id == doc_id, IngestionJob.job_type == "reindex")
        ).first()
        assert job2 is not None
        run_ingestion_pipeline(
            db,
            job2.id,
            embedding_service=FakeEmbeddingService(),
            vector_service=ChromaVectorService(client=fake_chroma),
            chunk_size=250,
            chunk_overlap=40,
            chunking_strategy="sentence",
        )
        versions = db.scalars(
            select(DocumentVersion)
            .where(DocumentVersion.document_id == doc_id)
            .order_by(DocumentVersion.version_number.asc())
        ).all()
        assert len(versions) == 2
        assert versions[0].is_active is False
        assert versions[1].is_active is True

    # Chat with reranker enabled & task_mode=summarize
    chat_resp = client.post(
        "/api/v1/chat",
        headers={"X-CSRF-Token": csrf},
        json={
            "workspace_id": ws_id,
            "question": "Summarize telemetry and reranking.",
            "task_mode": "summarize",
            "use_hybrid": True,
            "use_reranker": True,
        },
    )
    assert chat_resp.status_code == 200
    assert chat_resp.json()["insufficient_evidence"] is False
