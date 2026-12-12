"""Shared Pytest fixtures for offline unit/API tests and optional live integration tests."""

from collections.abc import AsyncIterator, Generator
import hashlib
import os
from pathlib import Path
import re
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from langchain_core.runnables import Runnable
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.security import login_rate_limiter
from app.db.base import Base
from app.db.session import get_db
import app.db.session as db_session_mod
import app.api.v1.chat as chat_api_mod
import app.workers.tasks as tasks_mod
from app.main import create_app


class FakeChromaCollection:
    """In-memory Chroma collection mock supporting metadata $and/$in filtering and cosine distance."""

    def __init__(self, name: str, metadata: dict[str, Any] | None = None) -> None:
        self.name = name
        self.metadata = metadata or {}
        self.rows: dict[str, dict[str, Any]] = {}

    def count(self) -> int:
        return len(self.rows)

    def upsert(
        self,
        ids: list[str],
        embeddings: list[list[float]],
        documents: list[str],
        metadatas: list[dict[str, Any]],
    ) -> None:
        for vid, vec, doc, meta in zip(ids, embeddings, documents, metadatas):
            self.rows[vid] = {
                "embedding": np.array(vec, dtype=np.float32),
                "document": doc,
                "metadata": dict(meta),
            }

    @staticmethod
    def _matches(meta: dict[str, Any], where: dict[str, Any] | None) -> bool:
        if not where:
            return True
        if "$and" in where:
            return all(FakeChromaCollection._matches(meta, cond) for cond in where["$and"])
        for k, v in where.items():
            if isinstance(v, dict) and "$in" in v:
                if meta.get(k) not in v["$in"]:
                    return False
            elif meta.get(k) != v:
                return False
        return True

    def delete(self, where: dict[str, Any] | None = None) -> None:
        to_remove = [vid for vid, rec in self.rows.items() if self._matches(rec["metadata"], where)]
        for vid in to_remove:
            self.rows.pop(vid, None)

    def get(self, where: dict[str, Any] | None = None, include: list | None = None) -> dict:
        matched = [vid for vid, rec in self.rows.items() if self._matches(rec["metadata"], where)]
        return {"ids": matched}

    def query(
        self,
        query_embeddings: list[list[float]],
        n_results: int,
        where: dict[str, Any] | None = None,
        include: list | None = None,
    ) -> dict:
        q = np.array(query_embeddings[0], dtype=np.float32)
        q_norm = float(np.linalg.norm(q)) or 1.0
        scored = []
        for vid, rec in self.rows.items():
            if not self._matches(rec["metadata"], where):
                continue
            v = rec["embedding"]
            v_norm = float(np.linalg.norm(v)) or 1.0
            sim = float(np.dot(q, v) / (q_norm * v_norm))
            dist = max(0.0, 1.0 - sim)
            scored.append((dist, vid, rec["document"], rec["metadata"]))
        scored.sort(key=lambda x: x[0])
        top = scored[:n_results]
        return {
            "ids": [[x[1] for x in top]],
            "documents": [[x[2] for x in top]],
            "metadatas": [[x[3] for x in top]],
            "distances": [[x[0] for x in top]],
        }


class FakeChromaClient:
    def __init__(self) -> None:
        self.collections: dict[str, FakeChromaCollection] = {}

    def heartbeat(self) -> int:
        return 1

    def get_or_create_collection(
        self, name: str, metadata: dict[str, Any] | None = None
    ) -> FakeChromaCollection:
        if name not in self.collections:
            self.collections[name] = FakeChromaCollection(name, metadata)
        return self.collections[name]

    def delete_collection(self, name: str) -> None:
        self.collections.pop(name, None)


class FakeEmbeddingService:
    """Deterministic local word-hash embeddings for offline testing."""

    dims = 64

    def _embed(self, text: str) -> list[float]:
        vec = np.zeros(self.dims, dtype=np.float32)
        tokens = re.findall(r"[a-zA-Z0-9_]+", (text or "").lower())
        for tok in tokens:
            idx = int(hashlib.sha256(tok.encode("utf-8")).hexdigest()[:8], 16) % self.dims
            vec[idx] += 1.0
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec.tolist()

    def embed_documents(self, texts: list[str], batch_size: int = 32) -> tuple[list[list[float]], str]:
        return [self._embed(t) for t in texts], "mock-gemini-embedding-2"

    def embed_query(self, query: str) -> tuple[list[float], str]:
        return self._embed(query), "mock-gemini-embedding-2"


class FakeLLMResponse:
    def __init__(self, content: str) -> None:
        self.content = content
        self.usage_metadata = {
            "input_tokens": 120,
            "output_tokens": 35,
            "total_tokens": 155,
        }


class FakeGeminiLLM(Runnable):
    """Mock LangChain Runnable chat model supporting invoke and astream while tracking calls."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def _synthesize(self, prompt_input: Any) -> str:
        text = str(prompt_input)
        self.calls.append(text)
        return (
            "Based on the retrieved sources [S1], the system uses the documented configuration "
            "and verified controls described in the uploaded files."
        )

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> FakeLLMResponse:
        return FakeLLMResponse(self._synthesize(input))

    async def astream(
        self, input: Any, config: Any = None, **kwargs: Any
    ) -> AsyncIterator[FakeLLMResponse]:
        full = self._synthesize(input)
        midpoint = len(full) // 2
        yield FakeLLMResponse(full[:midpoint])
        yield FakeLLMResponse(full[midpoint:])


@pytest.fixture()
def temp_upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("UPLOAD_DIRECTORY", str(upload_dir))
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-at-least-32-chars-long")
    get_settings.cache_clear()
    return upload_dir


@pytest.fixture()
def test_db(tmp_path: Path, temp_upload_dir: Path) -> Generator[sessionmaker, None, None]:
    db_file = tmp_path / "test_documind.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    TestingSessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    # Point module-level SessionLocal used by SSE background saver / workers to test DB
    orig_session_local = db_session_mod.SessionLocal
    orig_chat_session = chat_api_mod.SessionLocal
    orig_tasks_session = tasks_mod.SessionLocal
    db_session_mod.SessionLocal = TestingSessionLocal
    chat_api_mod.SessionLocal = TestingSessionLocal
    tasks_mod.SessionLocal = TestingSessionLocal
    login_rate_limiter._memory_buckets.clear()

    yield TestingSessionLocal

    db_session_mod.SessionLocal = orig_session_local
    chat_api_mod.SessionLocal = orig_chat_session
    tasks_mod.SessionLocal = orig_tasks_session
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture()
def fake_chroma() -> FakeChromaClient:
    return FakeChromaClient()


@pytest.fixture()
def fake_llm() -> FakeGeminiLLM:
    return FakeGeminiLLM()


@pytest.fixture()
def client(
    test_db: sessionmaker,
    fake_chroma: FakeChromaClient,
    fake_llm: FakeGeminiLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> Generator[TestClient, None, None]:
    app = create_app()

    def _override_get_db() -> Generator[Session, None, None]:
        db = test_db()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db

    # Patch external services so API tests run offline cleanly without real Redis/Chroma/Gemini
    monkeypatch.setattr(
        "app.api.v1.documents.dispatch_ingestion_job",
        lambda db, job, config_overrides=None: False,
    )
    monkeypatch.setattr(
        "app.services.vector_service.ChromaVectorService.client",
        property(lambda self: fake_chroma),
    )
    monkeypatch.setattr(
        "app.services.embedding_service.GeminiEmbeddingService.embed_documents",
        lambda self, texts, batch_size=32: FakeEmbeddingService().embed_documents(texts, batch_size),
    )
    monkeypatch.setattr(
        "app.services.embedding_service.GeminiEmbeddingService.embed_query",
        lambda self, query: FakeEmbeddingService().embed_query(query),
    )
    monkeypatch.setattr(
        "app.services.rag_service.RagGenerationService._build_llm",
        lambda self, streaming=False, model_override=None: (fake_llm, "mock-gemini-4-hydrogen"),
    )

    with TestClient(app) as c:
        yield c

    app.dependency_overrides.clear()
