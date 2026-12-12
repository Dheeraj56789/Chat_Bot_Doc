"""Optional external integration tests (MySQL, ChromaDB HTTP, and live Gemini API)."""

import os

import pytest
from sqlalchemy import create_engine, text

from app.core.config import get_settings
from app.services.embedding_service import GeminiEmbeddingService
from app.services.rag_service import RagGenerationService
from app.services.vector_service import ChromaVectorService


@pytest.mark.integration
def test_mysql_integration_if_configured():
    db_url = os.getenv("TEST_MYSQL_URL")
    if not db_url:
        pytest.skip("TEST_MYSQL_URL not set; skipping live MySQL integration test.")
    engine = create_engine(db_url, pool_pre_ping=True)
    with engine.connect() as conn:
        res = conn.execute(text("SELECT 1")).scalar()
        assert res == 1
    engine.dispose()


@pytest.mark.integration
def test_chromadb_http_integration_if_running():
    if not os.getenv("TEST_CHROMA_LIVE"):
        pytest.skip("TEST_CHROMA_LIVE not set; skipping live ChromaDB HTTP integration test.")
    svc = ChromaVectorService()
    assert svc.heartbeat() is True


@pytest.mark.live_gemini
def test_live_gemini_smoke_if_key_present():
    settings = get_settings()
    if not settings.effective_gemini_api_key:
        pytest.skip("GEMINI_API_KEY / GOOGLE_API_KEY not configured; skipping live Gemini smoke test.")

    emb_svc = GeminiEmbeddingService()
    vecs, emb_model = emb_svc.embed_documents(["DocuMind verifies Gemini embedding connectivity."])
    assert len(vecs) == 1
    assert len(vecs[0]) > 0

    rag_svc = RagGenerationService()
    from app.schemas.chat import SourceCitation

    ans = rag_svc.generate_answer(
        question="What does DocuMind verify?",
        context_blocks=[
            {
                "source_id": "S1",
                "document_id": "smoke-doc",
                "filename": "smoke.txt",
                "source_locator": "Paragraph 1",
                "content": "DocuMind verifies Gemini embedding and chat connectivity.",
            }
        ],
        citations=[
            SourceCitation(
                source_id="S1",
                document_id="smoke-doc",
                filename="smoke.txt",
                source_locator="Paragraph 1",
                snippet="DocuMind verifies Gemini embedding and chat connectivity.",
                relevance_score=0.95,
            )
        ],
        history_messages=[],
    )
    assert ans.insufficient_evidence is False
    assert ans.content
