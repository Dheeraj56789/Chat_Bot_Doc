"""DocuMind RAG evaluation runner measuring retrieval and generation quality."""

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from typing import Any

import numpy as np
from langchain_core.runnables import Runnable
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.db.base import Base, new_uuid
from app.db.models import AccountStatus, Document, DocumentChunk, DocumentStatus, DocumentVersion, User, Workspace
from app.services.chunking_service import chunk_sections
from app.services.extraction_service import extract_document_sections
from app.services.rag_service import INSUFFICIENT_EVIDENCE_MESSAGE, RagGenerationService
from app.services.retrieval_service import RetrievalService
from app.services.vector_service import ChromaVectorService

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_%.-]+")


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(text or "") if len(t) > 1}


class DeterministicEvalEmbeddings:
    """Offline hashed n-gram embedding model for reproducible retrieval evaluation without API calls."""

    def __init__(self, dims: int = 128) -> None:
        self.dims = dims

    def _embed(self, text: str) -> list[float]:
        vec = np.zeros(self.dims, dtype=np.float32)
        words = list(_tokens(text))
        for w in words:
            idx = int(hashlib.sha256(w.encode("utf-8")).hexdigest()[:8], 16) % self.dims
            vec[idx] += 1.0
        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec.tolist()

    def embed_documents(self, texts: list[str], batch_size: int = 32) -> tuple[list[list[float]], str]:
        return [self._embed(t) for t in texts], "offline-hash-128"

    def embed_query(self, query: str) -> tuple[list[float], str]:
        return self._embed(query), "offline-hash-128"


class InMemoryEvalCollection:
    """Lightweight in-memory cosine vector store mimicking Chroma collection API for offline eval."""

    def __init__(self, name: str, metadata: dict[str, Any] | None = None) -> None:
        self.name = name
        self.metadata = metadata or {}
        self.records: dict[str, dict[str, Any]] = {}

    def count(self) -> int:
        return len(self.records)

    def upsert(self, ids: list[str], embeddings: list[list[float]], documents: list[str], metadatas: list[dict]) -> None:
        for vid, emb, doc, meta in zip(ids, embeddings, documents, metadatas):
            self.records[vid] = {"embedding": np.array(emb, dtype=np.float32), "document": doc, "metadata": meta}

    def delete(self, where: dict | None = None) -> None:
        self.records.clear()

    def get(self, where: dict | None = None, include: list | None = None) -> dict:
        return {"ids": list(self.records.keys())}

    def query(
        self,
        query_embeddings: list[list[float]],
        n_results: int,
        where: dict | None = None,
        include: list | None = None,
    ) -> dict:
        q = np.array(query_embeddings[0], dtype=np.float32)
        q_norm = float(np.linalg.norm(q)) or 1.0
        scored = []
        for vid, rec in self.records.items():
            v = rec["embedding"]
            v_norm = float(np.linalg.norm(v)) or 1.0
            cos_sim = float(np.dot(q, v) / (q_norm * v_norm))
            cos_dist = max(0.0, 1.0 - cos_sim)
            scored.append((cos_dist, vid, rec["document"], rec["metadata"]))
        scored.sort(key=lambda x: x[0])
        top = scored[:n_results]
        return {
            "ids": [[x[1] for x in top]],
            "documents": [[x[2] for x in top]],
            "metadatas": [[x[3] for x in top]],
            "distances": [[x[0] for x in top]],
        }


class InMemoryEvalChromaClient:
    def __init__(self) -> None:
        self.collections: dict[str, InMemoryEvalCollection] = {}

    def heartbeat(self) -> int:
        return 1

    def get_or_create_collection(self, name: str, metadata: dict | None = None) -> InMemoryEvalCollection:
        if name not in self.collections:
            self.collections[name] = InMemoryEvalCollection(name, metadata)
        return self.collections[name]

    def delete_collection(self, name: str) -> None:
        self.collections.pop(name, None)


class GroundedExtractiveStubLLM(Runnable):
    """Offline deterministic Runnable generator that extracts matching sentences from retrieved context."""

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        text = str(input)
        ctx_match = re.search(
            r"<retrieved_documents_untrusted_data>(.*?)</retrieved_documents_untrusted_data>",
            text,
            re.DOTALL,
        )
        q_match = re.search(r"User question:\s*(.+)$", text, re.DOTALL)
        context = ctx_match.group(1) if ctx_match else ""
        question = q_match.group(1).strip() if q_match else ""
        q_toks = _tokens(question)

        lines = []
        for block in context.split("\n\n"):
            sid_m = re.match(r"\[(S\d+)\]", block.strip())
            sid = sid_m.group(1) if sid_m else "S1"
            body = block.split("---\n", 1)[1].rsplit("\n---", 1)[0] if "---\n" in block else block
            for sent in re.split(r"(?<=[.!?])\s+|\n", body):
                s_clean = sent.strip()
                if not s_clean:
                    continue
                overlap = len(q_toks & _tokens(s_clean))
                if overlap > 0:
                    lines.append((overlap, f"{s_clean} [{sid}]"))

        lines.sort(key=lambda x: x[0], reverse=True)
        answer = " ".join(x[1] for x in lines[:3]) or "The answer cannot be established from the uploaded sources."
        return type("Resp", (), {"content": answer, "usage_metadata": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}})()


@dataclass
class EvalMetrics:
    total_questions: int
    answerable_questions: int
    unanswerable_questions: int
    recall_at_k: float
    precision_at_k: float
    mrr: float
    context_relevance: float
    answer_faithfulness: float
    answer_relevance: float
    citation_correctness: float
    unsupported_answer_accuracy: float


def run_evaluation(
    *,
    dataset_path: Path,
    docs_dir: Path,
    mode: str = "offline",
    top_k: int = 4,
    use_ragas: bool = False,
    delay_seconds: float = 0.0,
) -> dict[str, Any]:
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    if mode == "live":
        from app.services.embedding_service import GeminiEmbeddingService

        emb_svc: Any = GeminiEmbeddingService()
        vec_svc = ChromaVectorService()
        rag_svc = RagGenerationService()
    else:
        emb_svc = DeterministicEvalEmbeddings()
        vec_svc = ChromaVectorService(client=InMemoryEvalChromaClient())
        rag_svc = RagGenerationService(llm_override=GroundedExtractiveStubLLM())

    with Session() as db:
        user = User(id=new_uuid(), email="eval@documind.local", full_name="Eval Runner", password_hash="x", status=AccountStatus.ACTIVE)
        ws = Workspace(id=new_uuid(), owner_id=user.id, name="Eval Workspace", chroma_collection_name=f"eval_{new_uuid()[:8]}")
        db.add_all([user, ws])
        db.flush()

        for file_path in sorted(docs_dir.iterdir()):
            if not file_path.is_file():
                continue
            doc_id = new_uuid()
            ext = file_path.suffix.lstrip(".")
            doc = Document(
                id=doc_id,
                workspace_id=ws.id,
                owner_id=user.id,
                original_filename=file_path.name,
                stored_filename=file_path.name,
                file_extension=ext,
                mime_type="text/plain",
                file_size_bytes=file_path.stat().st_size,
                file_sha256=hashlib.sha256(file_path.read_bytes()).hexdigest(),
                status=DocumentStatus.READY,
                progress_percent=100,
            )
            db.add(doc)
            db.flush()

            extraction = extract_document_sections(
                file_path,
                extension=ext,
                document_id=doc.id,
                workspace_id=ws.id,
                owner_id=user.id,
                filename=file_path.name,
            )
            chunks = chunk_sections(extraction.sections, version_number=1, chunk_size=500, chunk_overlap=80)
            vecs, model_name = emb_svc.embed_documents([c.content for c in chunks])
            vec_svc.upsert_chunks(
                collection_name=ws.chroma_collection_name,
                chunks=chunks,
                embeddings=vecs,
                embedding_model=model_name,
            )
            ver = DocumentVersion(
                id=new_uuid(),
                document_id=doc.id,
                version_number=1,
                chunk_size=500,
                chunk_overlap=80,
                chunking_strategy="recursive",
                embedding_model=model_name,
                embedding_dimensions=len(vecs[0]),
                chunk_count=len(chunks),
            )
            db.add(ver)
            db.flush()
            for c in chunks:
                db.add(
                    DocumentChunk(
                        id=new_uuid(),
                        document_id=doc.id,
                        document_version_id=ver.id,
                        workspace_id=ws.id,
                        owner_id=user.id,
                        vector_id=c.vector_id,
                        chunk_index=c.chunk_index,
                        content=c.content,
                        char_count=c.char_count,
                        page_number=c.page_number,
                        section_heading=c.section_heading,
                        paragraph_index=c.paragraph_index,
                        source_locator=c.source_locator,
                        embedding_model=model_name,
                    )
                )
            doc.chunk_count = len(chunks)
        db.commit()

        retrieval_svc = RetrievalService(embedding_service=emb_svc, vector_service=vec_svc)

        recall_scores: list[float] = []
        precision_scores: list[float] = []
        rr_scores: list[float] = []
        ctx_rel_scores: list[float] = []
        faithfulness_scores: list[float] = []
        ans_rel_scores: list[float] = []
        citation_correct_scores: list[float] = []
        unsupported_correct = 0
        answerable_count = 0
        unanswerable_count = 0
        ragas_rows: list[dict[str, Any]] = []

        for item in dataset:
            question = item["question"]
            expected_docs = set(item.get("expected_documents") or [])
            expected_answer = item.get("expected_answer", "")
            expected_kw = [k.lower() for k in (item.get("expected_keywords") or [])]
            answerable = bool(item.get("answerable", True))

            ret = retrieval_svc.retrieve(
                db,
                owner_id=user.id,
                workspace=ws,
                question=question,
                top_k=top_k,
                use_hybrid=True,
                use_reranker=False,
            )
            try:
                gen = rag_svc.generate_answer(
                    question=question,
                    context_blocks=ret.context_blocks,
                    citations=ret.citations,
                    history_messages=[],
                )
            except Exception:
                if mode == "live":
                    time.sleep(62.0)
                    gen = rag_svc.generate_answer(
                        question=question,
                        context_blocks=ret.context_blocks,
                        citations=ret.citations,
                        history_messages=[],
                    )
                else:
                    raise
            if delay_seconds > 0 and not ret.insufficient_evidence:
                time.sleep(delay_seconds)

            retrieved_docs = [c.filename for c in ret.citations]
            if answerable:
                answerable_count += 1
                hits_set = set(retrieved_docs)
                recall = len(hits_set & expected_docs) / len(expected_docs) if expected_docs else 1.0
                prec = sum(1 for fn in retrieved_docs if fn in expected_docs) / len(retrieved_docs) if retrieved_docs else 0.0
                rr = 0.0
                for rank, fn in enumerate(retrieved_docs, start=1):
                    if fn in expected_docs:
                        rr = 1.0 / rank
                        break
                recall_scores.append(recall)
                precision_scores.append(prec)
                rr_scores.append(rr)

                q_toks = _tokens(question)
                ctx_text = " ".join(b["content"] for b in ret.context_blocks)
                ctx_toks = _tokens(ctx_text)
                ctx_rel = len(q_toks & ctx_toks) / len(q_toks) if q_toks else 0.0
                ctx_rel_scores.append(ctx_rel)

                ans_toks = _tokens(gen.content)
                faithfulness = len(ans_toks & ctx_toks) / len(ans_toks) if ans_toks else 0.0
                faithfulness_scores.append(faithfulness)

                exp_toks = _tokens(expected_answer)
                kw_hits = sum(1 for kw in expected_kw if kw in gen.content.lower()) / len(expected_kw) if expected_kw else 0.0
                tok_overlap = len(ans_toks & exp_toks) / len(exp_toks) if exp_toks else 0.0
                ans_rel_scores.append(max(kw_hits, tok_overlap))

                cited_correct = 1.0 if (set(retrieved_docs) & expected_docs) else 0.0
                citation_correct_scores.append(cited_correct)

                ragas_rows.append(
                    {
                        "user_input": question,
                        "response": gen.content,
                        "retrieved_contexts": [b["content"] for b in ret.context_blocks],
                        "reference": expected_answer,
                    }
                )
            else:
                unanswerable_count += 1
                refused = gen.insufficient_evidence or INSUFFICIENT_EVIDENCE_MESSAGE[:30].lower() in gen.content.lower() or "cannot be established" in gen.content.lower()
                if refused:
                    unsupported_correct += 1

    def _avg(vals: list[float]) -> float:
        return round(sum(vals) / len(vals), 4) if vals else 0.0

    metrics = EvalMetrics(
        total_questions=len(dataset),
        answerable_questions=answerable_count,
        unanswerable_questions=unanswerable_count,
        recall_at_k=_avg(recall_scores),
        precision_at_k=_avg(precision_scores),
        mrr=_avg(rr_scores),
        context_relevance=_avg(ctx_rel_scores),
        answer_faithfulness=_avg(faithfulness_scores),
        answer_relevance=_avg(ans_rel_scores),
        citation_correctness=_avg(citation_correct_scores),
        unsupported_answer_accuracy=round(unsupported_correct / unanswerable_count, 4) if unanswerable_count else 1.0,
    )

    result: dict[str, Any] = {
        "mode": mode,
        "top_k": top_k,
        "metrics": metrics.__dict__,
    }

    if use_ragas:
        try:
            from datasets import Dataset
            from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings
            from ragas import evaluate
            from ragas.metrics import answer_relevancy, context_precision, context_recall, faithfulness

            settings = get_settings()
            if not settings.effective_gemini_api_key:
                result["ragas"] = {"status": "skipped", "reason": "No Gemini API key configured."}
            else:
                ds = Dataset.from_list(ragas_rows)
                ragas_res = evaluate(
                    ds,
                    metrics=[faithfulness, answer_relevancy, context_precision, context_recall],
                    llm=ChatGoogleGenerativeAI(
                        model=settings.gemini_chat_model,
                        google_api_key=settings.effective_gemini_api_key,
                    ),
                    embeddings=GoogleGenerativeAIEmbeddings(
                        model=f"models/{settings.gemini_embedding_model}",
                        google_api_key=settings.effective_gemini_api_key,
                    ),
                )
                result["ragas"] = {"status": "completed", "scores": dict(ragas_res)}
        except ImportError:
            result["ragas"] = {"status": "skipped", "reason": "Optional ragas package not installed."}
        except Exception as exc:
            result["ragas"] = {"status": "error", "reason": str(exc)}

    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate DocuMind RAG pipeline.")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--top-k", type=int, default=4)
    parser.add_argument("--use-ragas", action="store_true")
    parser.add_argument("--delay-seconds", type=float, default=0.0)
    args = parser.parse_args()

    base = Path(__file__).resolve().parent
    report = run_evaluation(
        dataset_path=base / "dataset.json",
        docs_dir=base / "sample_docs",
        mode=args.mode,
        top_k=args.top_k,
        use_ragas=args.use_ragas,
        delay_seconds=args.delay_seconds if args.delay_seconds > 0 else (3.5 if args.mode == "live" else 0.0),
    )
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
