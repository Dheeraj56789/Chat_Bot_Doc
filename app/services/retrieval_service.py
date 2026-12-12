"""Advanced retrieval pipeline: Dense ChromaDB search, MMR, BM25 + RRF hybrid, and optional reranking."""

from dataclasses import dataclass
import logging
import math
import re
from typing import Any

from rank_bm25 import BM25Okapi
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.models import Document, DocumentChunk, DocumentStatus, Workspace
from app.schemas.chat import SourceCitation
from app.services.embedding_service import GeminiEmbeddingService
from app.services.vector_service import ChromaVectorService, VectorHit

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does",
    "for", "from", "had", "has", "have", "how", "in", "is", "it", "its",
    "of", "on", "or", "that", "the", "this", "to", "was", "were", "what",
    "when", "where", "which", "who", "why", "will", "with",
})


def _stem_token(tok: str) -> str:
    """Lightweight suffix normalization so plurals/inflections match in BM25."""
    if len(tok) > 5 and tok.endswith("ing"):
        return tok[:-3]
    if len(tok) > 4 and tok.endswith("es"):
        return tok[:-2]
    if len(tok) > 4 and tok.endswith("ed"):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def _tokenize(text: str, *, remove_stopwords: bool = False) -> list[str]:
    tokens = [tok.lower() for tok in _TOKEN_RE.findall(text or "")]
    if remove_stopwords:
        return [_stem_token(t) for t in tokens if len(t) > 1 and t not in _STOPWORDS]
    return tokens


@dataclass
class RetrievalOutput:
    citations: list[SourceCitation]
    context_blocks: list[dict[str, Any]]
    insufficient_evidence: bool
    authorized_document_ids: list[str]


class RetrievalService:
    """Performs workspace-isolated dense, hybrid (BM25 + RRF), MMR, and optional reranked retrieval."""

    def __init__(
        self,
        embedding_service: GeminiEmbeddingService | None = None,
        vector_service: ChromaVectorService | None = None,
    ) -> None:
        self.settings = get_settings()
        self.embedding_service = embedding_service or GeminiEmbeddingService()
        self.vector_service = vector_service or ChromaVectorService()
        self._cross_encoder: Any = None
        self._cross_encoder_attempted = False

    def _get_authorized_documents(
        self,
        db: Session,
        *,
        owner_id: str,
        workspace: Workspace,
        selected_document_ids: list[str] | None,
    ) -> list[Document]:
        """Strictly resolve READY documents owned by the user in this workspace."""
        stmt = select(Document).where(
            Document.owner_id == owner_id,
            Document.workspace_id == workspace.id,
            Document.status == DocumentStatus.READY,
        )
        if selected_document_ids:
            cleaned_ids = [doc_id.strip() for doc_id in selected_document_ids if doc_id.strip()]
            if not cleaned_ids:
                return []
            stmt = stmt.where(Document.id.in_(cleaned_ids))
        return list(db.scalars(stmt).all())

    def _bm25_search(
        self,
        db: Session,
        *,
        query: str,
        owner_id: str,
        workspace_id: str,
        authorized_doc_ids: list[str],
        doc_name_map: dict[str, str],
        limit: int,
    ) -> list[VectorHit]:
        """Keyword retrieval over relational DocumentChunk records belonging to authorized documents."""
        query_tokens = _tokenize(query, remove_stopwords=True)
        if not query_tokens or not authorized_doc_ids:
            return []

        rows = db.scalars(
            select(DocumentChunk).where(
                DocumentChunk.owner_id == owner_id,
                DocumentChunk.workspace_id == workspace_id,
                DocumentChunk.document_id.in_(authorized_doc_ids),
            )
        ).all()
        if not rows:
            return []

        corpus = [_tokenize(r.content, remove_stopwords=True) for r in rows]
        bm25 = BM25Okapi(corpus)
        raw_scores = bm25.get_scores(query_tokens)
        if len(raw_scores) == 0:
            return []

        query_set = set(query_tokens)
        scored_pairs = sorted(
            zip(rows, corpus, raw_scores),
            key=lambda pair: float(pair[2]),
            reverse=True,
        )[:limit]

        hits: list[VectorHit] = []
        for row, doc_tokens, score in scored_pairs:
            raw_val = float(score)
            doc_set = set(doc_tokens)
            overlap_count = len(query_set & doc_set)
            if overlap_count == 0:
                continue
            coverage = overlap_count / len(query_set)
            # Require meaningful query-term overlap so single incidental word matches don't pass
            if len(query_set) >= 3 and (overlap_count < 2 and coverage < 0.30):
                continue
            bm25_sat = max(0.0, raw_val) / (max(0.0, raw_val) + 2.5) if raw_val > 0 else 0.0
            calibrated_score = min(1.0, 0.45 * bm25_sat + 0.55 * coverage)
            hits.append(
                VectorHit(
                    vector_id=row.vector_id,
                    content=row.content,
                    score=calibrated_score,
                    distance=1.0 - calibrated_score,
                    metadata={
                        "chunk_id": row.vector_id,
                        "document_id": row.document_id,
                        "workspace_id": row.workspace_id,
                        "owner_id": row.owner_id,
                        "filename": doc_name_map.get(row.document_id, "document"),
                        "page_number": row.page_number if row.page_number is not None else -1,
                        "section": row.section_heading or "",
                        "paragraph_index": row.paragraph_index if row.paragraph_index is not None else -1,
                        "source_locator": row.source_locator,
                        "chunk_index": row.chunk_index,
                    },
                )
            )
        return hits

    @staticmethod
    def _reciprocal_rank_fusion(
        dense_hits: list[VectorHit],
        bm25_hits: list[VectorHit],
        k_rrf: int = 60,
    ) -> list[VectorHit]:
        """Combine dense and BM25 ranked lists via Reciprocal Rank Fusion."""
        combined: dict[str, dict[str, Any]] = {}

        def _add_list(hits: list[VectorHit], weight: float) -> None:
            for rank, hit in enumerate(hits, start=1):
                entry = combined.get(hit.vector_id)
                rrf_contrib = weight / (k_rrf + rank)
                if entry is None:
                    combined[hit.vector_id] = {
                        "hit": hit,
                        "rrf": rrf_contrib,
                        "max_raw": hit.score,
                    }
                else:
                    entry["rrf"] += rrf_contrib
                    entry["max_raw"] = max(entry["max_raw"], hit.score)

        _add_list(dense_hits, weight=1.15)
        _add_list(bm25_hits, weight=0.85)

        if not combined:
            return []

        max_rrf = max(v["rrf"] for v in combined.values()) or 1.0
        merged: list[VectorHit] = []
        for item in sorted(combined.values(), key=lambda x: x["rrf"], reverse=True):
            hit: VectorHit = item["hit"]
            max_raw = float(item["max_raw"])
            rrf_ratio = float(item["rrf"] / max_rrf)
            # Keep score anchored to evidence strength so rank normalization cannot inflate weak hits
            blended_score = 0.72 * max_raw + 0.28 * (rrf_ratio * max_raw)
            merged.append(
                VectorHit(
                    vector_id=hit.vector_id,
                    content=hit.content,
                    score=min(1.0, max(0.0, blended_score)),
                    distance=hit.distance,
                    metadata=hit.metadata,
                )
            )
        return merged

    @staticmethod
    def _apply_mmr(hits: list[VectorHit], top_k: int, lambda_mult: float = 0.72) -> list[VectorHit]:
        """Maximal Marginal Relevance diversification using Jaccard token overlap."""
        if len(hits) <= top_k:
            return hits

        token_sets = [set(_tokenize(h.content)) for h in hits]
        selected_indices: list[int] = [0]
        candidate_indices = list(range(1, len(hits)))

        while len(selected_indices) < top_k and candidate_indices:
            best_idx = candidate_indices[0]
            best_mmr = -math.inf
            for idx in candidate_indices:
                rel = hits[idx].score
                max_sim = 0.0
                cand_tokens = token_sets[idx]
                for sel_idx in selected_indices:
                    sel_tokens = token_sets[sel_idx]
                    union = cand_tokens | sel_tokens
                    if union:
                        sim = len(cand_tokens & sel_tokens) / len(union)
                        if sim > max_sim:
                            max_sim = sim
                mmr_score = lambda_mult * rel - (1.0 - lambda_mult) * max_sim
                if mmr_score > best_mmr:
                    best_mmr = mmr_score
                    best_idx = idx
            selected_indices.append(best_idx)
            candidate_indices.remove(best_idx)

        return [hits[i] for i in selected_indices]

    def _rerank(self, query: str, hits: list[VectorHit]) -> list[VectorHit]:
        """Optional Cross-Encoder reranking when RERANKER_ENABLED is true."""
        if not hits:
            return hits
        if not self._cross_encoder_attempted:
            self._cross_encoder_attempted = True
            try:
                from sentence_transformers import CrossEncoder

                self._cross_encoder = CrossEncoder(self.settings.reranker_model)
            except Exception as exc:
                logger.warning(
                    "CrossEncoder unavailable (%s); continuing with lexical-semantic rerank fallback.",
                    exc,
                )
                self._cross_encoder = None

        if self._cross_encoder is not None:
            pairs = [(query, h.content) for h in hits]
            scores = self._cross_encoder.predict(pairs)
            reranked = []
            for hit, raw_score in zip(hits, scores):
                # Sigmoid normalization of logit score into [0, 1]
                prob = 1.0 / (1.0 + math.exp(-float(raw_score)))
                blended = 0.65 * prob + 0.35 * hit.score
                reranked.append(
                    VectorHit(
                        vector_id=hit.vector_id,
                        content=hit.content,
                        score=min(1.0, max(0.0, blended)),
                        distance=hit.distance,
                        metadata=hit.metadata,
                    )
                )
            return sorted(reranked, key=lambda h: h.score, reverse=True)

        # Lightweight deterministic fallback when optional sentence-transformers package is absent
        q_tokens = set(_tokenize(query))
        reranked_fallback: list[VectorHit] = []
        for hit in hits:
            c_tokens = set(_tokenize(hit.content))
            overlap = (len(q_tokens & c_tokens) / len(q_tokens)) if q_tokens else 0.0
            blended = 0.75 * hit.score + 0.25 * overlap
            reranked_fallback.append(
                VectorHit(
                    vector_id=hit.vector_id,
                    content=hit.content,
                    score=min(1.0, max(0.0, blended)),
                    distance=hit.distance,
                    metadata=hit.metadata,
                )
            )
        return sorted(reranked_fallback, key=lambda h: h.score, reverse=True)

    def retrieve(
        self,
        db: Session,
        *,
        owner_id: str,
        workspace: Workspace,
        question: str,
        selected_document_ids: list[str] | None = None,
        top_k: int | None = None,
        use_hybrid: bool | None = None,
        use_reranker: bool | None = None,
        task_mode: str = "qa",
    ) -> RetrievalOutput:
        """Retrieve relevant, authorized chunks with citations for RAG generation."""
        docs = self._get_authorized_documents(
            db,
            owner_id=owner_id,
            workspace=workspace,
            selected_document_ids=selected_document_ids,
        )
        if not docs:
            return RetrievalOutput(
                citations=[],
                context_blocks=[],
                insufficient_evidence=True,
                authorized_document_ids=[],
            )

        authorized_doc_ids = [d.id for d in docs]
        doc_name_map = {d.id: d.original_filename for d in docs}

        k = top_k or self.settings.retrieval_top_k
        fetch_k = max(k, self.settings.retrieval_fetch_k)
        hybrid = self.settings.hybrid_retrieval_enabled if use_hybrid is None else use_hybrid
        rerank = self.settings.reranker_enabled if use_reranker is None else use_reranker

        query_vector, _ = self.embedding_service.embed_query(question)
        dense_hits = self.vector_service.query_similar(
            collection_name=workspace.chroma_collection_name,
            query_embedding=query_vector,
            owner_id=owner_id,
            workspace_id=workspace.id,
            authorized_document_ids=authorized_doc_ids,
            top_k=fetch_k,
        )

        if hybrid:
            bm25_hits = self._bm25_search(
                db,
                query=question,
                owner_id=owner_id,
                workspace_id=workspace.id,
                authorized_doc_ids=authorized_doc_ids,
                doc_name_map=doc_name_map,
                limit=fetch_k,
            )
            candidates = self._reciprocal_rank_fusion(dense_hits, bm25_hits) if bm25_hits else dense_hits
        else:
            bm25_hits = []
            candidates = dense_hits

        if not candidates:
            return RetrievalOutput(
                citations=[],
                context_blocks=[],
                insufficient_evidence=True,
                authorized_document_ids=authorized_doc_ids,
            )

        if rerank:
            candidates = self._rerank(question, candidates)

        # For document-wide modes like summarize/compare across multiple docs, ensure breadth
        min_rel = self.settings.retrieval_min_relevance
        if task_mode in {"summarize", "compare", "key_points", "definitions", "faqs"}:
            min_rel = min(min_rel, 0.15)
        elif len(query_vector) >= 512 and not bm25_hits:
            # High-dimensional dense embeddings (e.g. gemini-embedding-2, 3072d) exhibit a
            # ~0.55-0.63 cosine baseline on unrelated English text; require stronger dense
            # confidence when lexical BM25 finds zero matching chunks.
            min_rel = max(min_rel, 0.72)

        relevant = [h for h in candidates if h.score >= min_rel]
        if not relevant:
            return RetrievalOutput(
                citations=[],
                context_blocks=[],
                insufficient_evidence=True,
                authorized_document_ids=authorized_doc_ids,
            )

        if self.settings.retrieval_use_mmr:
            selected = self._apply_mmr(relevant, top_k=k)
        else:
            selected = relevant[:k]

        # Enforce ownership & workspace check one final time before building citations
        allowed_set = set(authorized_doc_ids)
        citations: list[SourceCitation] = []
        context_blocks: list[dict[str, Any]] = []

        for idx, hit in enumerate(selected, start=1):
            meta = hit.metadata or {}
            doc_id = str(meta.get("document_id", ""))
            if doc_id not in allowed_set:
                continue
            raw_page = meta.get("page_number")
            page_num = int(raw_page) if isinstance(raw_page, int) and raw_page > 0 else None
            raw_para = meta.get("paragraph_index")
            para_idx = int(raw_para) if isinstance(raw_para, int) and raw_para > 0 else None
            section = str(meta.get("section") or "").strip() or None
            filename = doc_name_map.get(doc_id, str(meta.get("filename") or "document"))
            locator = str(meta.get("source_locator") or "").strip()
            if not locator:
                if page_num is not None:
                    locator = f"Page {page_num}"
                elif section:
                    locator = f"Section: {section}"
                else:
                    locator = "Excerpt"

            source_id = f"S{idx}"
            snippet = hit.content[:360].strip()
            if len(hit.content) > 360:
                snippet += "..."

            citations.append(
                SourceCitation(
                    source_id=source_id,
                    document_id=doc_id,
                    filename=filename,
                    page_number=page_num,
                    section_heading=section,
                    paragraph_index=para_idx,
                    source_locator=locator,
                    snippet=snippet,
                    relevance_score=round(float(hit.score), 4),
                    chunk_index=int(meta["chunk_index"]) if "chunk_index" in meta else None,
                )
            )
            context_blocks.append(
                {
                    "source_id": source_id,
                    "document_id": doc_id,
                    "filename": filename,
                    "source_locator": locator,
                    "content": hit.content,
                }
            )

        return RetrievalOutput(
            citations=citations,
            context_blocks=context_blocks,
            insufficient_evidence=len(citations) == 0,
            authorized_document_ids=authorized_doc_ids,
        )
