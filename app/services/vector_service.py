"""ChromaDB HTTP vector store service with strict tenant & ownership isolation."""

from dataclasses import dataclass
import logging
from typing import Any

import chromadb
from chromadb.config import Settings as ChromaSettings

from app.core.config import get_settings
from app.core.exceptions import ExternalServiceError
from app.services.chunking_service import TextChunk

logger = logging.getLogger(__name__)


@dataclass
class VectorHit:
    vector_id: str
    content: str
    score: float
    distance: float
    metadata: dict[str, Any]


class ChromaVectorService:
    """Wrapper around ChromaDB HttpClient enforcing workspace/owner/document isolation."""

    def __init__(self, client: Any | None = None) -> None:
        self.settings = get_settings()
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            headers = {}
            if self.settings.chroma_auth_token:
                headers["X-Chroma-Token"] = self.settings.chroma_auth_token
                headers["Authorization"] = f"Bearer {self.settings.chroma_auth_token}"
            try:
                self._client = chromadb.HttpClient(
                    host=self.settings.chroma_host,
                    port=self.settings.chroma_port,
                    ssl=self.settings.chroma_ssl,
                    headers=headers or None,
                    settings=ChromaSettings(anonymized_telemetry=False),
                )
            except Exception as exc:
                raise ExternalServiceError("Unable to initialize ChromaDB client.") from exc
        return self._client

    def heartbeat(self) -> bool:
        """Check ChromaDB availability."""
        try:
            self.client.heartbeat()
            return True
        except Exception:
            return False

    def get_or_create_collection(
        self,
        collection_name: str,
        *,
        embedding_model: str | None = None,
        embedding_dimensions: int | None = None,
    ) -> Any:
        """Get or create workspace Chroma collection with cosine similarity space."""
        metadata: dict[str, Any] = {"hnsw:space": "cosine"}
        if embedding_model:
            metadata["embedding_model"] = embedding_model
        if embedding_dimensions:
            metadata["embedding_dimensions"] = int(embedding_dimensions)
        try:
            return self.client.get_or_create_collection(
                name=collection_name,
                metadata=metadata,
            )
        except Exception as exc:
            logger.error("Chroma get_or_create_collection failed for %s: %s", collection_name, exc)
            raise ExternalServiceError("Vector database collection error.") from exc

    def upsert_chunks(
        self,
        *,
        collection_name: str,
        chunks: list[TextChunk],
        embeddings: list[list[float]],
        embedding_model: str,
        batch_size: int = 64,
    ) -> int:
        """Batch upsert chunks and embeddings into ChromaDB."""
        if len(chunks) != len(embeddings):
            raise ValueError("Chunks and embeddings length mismatch.")
        if not chunks:
            return 0

        dims = len(embeddings[0])
        collection = self.get_or_create_collection(
            collection_name,
            embedding_model=embedding_model,
            embedding_dimensions=dims,
        )

        # Verify collection metadata does not mix incompatible embedding models
        col_meta = getattr(collection, "metadata", None) or {}
        existing_model = col_meta.get("embedding_model")
        existing_dim = col_meta.get("embedding_dimensions")
        if existing_dim and int(existing_dim) != dims:
            raise ExternalServiceError(
                f"Collection embedding dimension mismatch ({existing_dim} vs {dims}). Re-index required."
            )
        if existing_model and existing_model != embedding_model:
            logger.warning(
                "Collection %s was created with %s; indexing with %s (dims=%d).",
                collection_name,
                existing_model,
                embedding_model,
                dims,
            )

        total_upserted = 0
        for idx in range(0, len(chunks), batch_size):
            batch_chunks = chunks[idx : idx + batch_size]
            batch_vecs = embeddings[idx : idx + batch_size]
            ids = [c.vector_id for c in batch_chunks]
            documents = [c.content for c in batch_chunks]
            metadatas = [
                {
                    "chunk_id": c.vector_id,
                    "document_id": c.document_id,
                    "workspace_id": c.workspace_id,
                    "owner_id": c.owner_id,
                    "filename": c.filename,
                    "page_number": c.page_number if c.page_number is not None else -1,
                    "section": c.section_heading or "",
                    "paragraph_index": c.paragraph_index if c.paragraph_index is not None else -1,
                    "source_locator": c.source_locator,
                    "chunk_index": c.chunk_index,
                    "embedding_model": embedding_model,
                }
                for c in batch_chunks
            ]
            collection.upsert(
                ids=ids,
                embeddings=batch_vecs,
                documents=documents,
                metadatas=metadatas,
            )
            total_upserted += len(ids)

        return total_upserted

    def delete_document_vectors(
        self,
        *,
        collection_name: str,
        document_id: str,
        owner_id: str,
        workspace_id: str,
    ) -> None:
        """Delete all vectors belonging to a specific owned document."""
        try:
            collection = self.get_or_create_collection(collection_name)
            collection.delete(
                where={
                    "$and": [
                        {"document_id": document_id},
                        {"owner_id": owner_id},
                        {"workspace_id": workspace_id},
                    ]
                }
            )
        except Exception as exc:
            logger.error("Failed deleting vectors for doc=%s: %s", document_id, exc)
            raise ExternalServiceError("Failed to remove document vectors from ChromaDB.") from exc

    def delete_collection(self, collection_name: str) -> None:
        """Delete an entire workspace collection when a workspace is deleted."""
        try:
            self.client.delete_collection(name=collection_name)
        except Exception:
            # Collection may not exist yet if no documents were indexed.
            pass

    def query_similar(
        self,
        *,
        collection_name: str,
        query_embedding: list[float],
        owner_id: str,
        workspace_id: str,
        authorized_document_ids: list[str],
        top_k: int = 12,
    ) -> list[VectorHit]:
        """Search vectors strictly scoped to authenticated owner, workspace, and document IDs."""
        if not authorized_document_ids:
            return []

        collection = self.get_or_create_collection(collection_name)
        if collection.count() == 0:
            return []

        where_filter: dict[str, Any] = {
            "$and": [
                {"owner_id": owner_id},
                {"workspace_id": workspace_id},
                {"document_id": {"$in": authorized_document_ids}},
            ]
        }

        n_results = min(max(1, top_k), max(1, collection.count()))
        results = collection.query(
            query_embeddings=[query_embedding],
            n_results=n_results,
            where=where_filter,
            include=["documents", "metadatas", "distances"],
        )

        ids_list = (results.get("ids") or [[]])[0]
        docs_list = (results.get("documents") or [[]])[0]
        metas_list = (results.get("metadatas") or [[]])[0]
        dists_list = (results.get("distances") or [[]])[0]

        allowed_set = set(authorized_document_ids)
        hits: list[VectorHit] = []
        for vec_id, doc_text, meta, dist in zip(ids_list, docs_list, metas_list, dists_list):
            meta = meta or {}
            # Defense-in-depth verification: never pass unauthorized chunks downstream
            if (
                meta.get("owner_id") != owner_id
                or meta.get("workspace_id") != workspace_id
                or meta.get("document_id") not in allowed_set
            ):
                logger.error("Blocked unauthorized vector hit vec_id=%s", vec_id)
                continue

            # Chroma cosine distance is in [0, 2] (0 = identical); convert to similarity [0, 1]
            distance_val = float(dist) if dist is not None else 1.0
            similarity = max(0.0, min(1.0, 1.0 - distance_val))
            hits.append(
                VectorHit(
                    vector_id=str(vec_id),
                    content=doc_text or "",
                    score=similarity,
                    distance=distance_val,
                    metadata=meta,
                )
            )
        return hits

    def check_document_consistency(
        self,
        *,
        collection_name: str,
        document_id: str,
        owner_id: str,
        workspace_id: str,
        expected_chunk_count: int,
    ) -> dict[str, Any]:
        """Compare indexed Chroma vector count against expected MySQL chunk count."""
        collection = self.get_or_create_collection(collection_name)
        got = collection.get(
            where={
                "$and": [
                    {"document_id": document_id},
                    {"owner_id": owner_id},
                    {"workspace_id": workspace_id},
                ]
            },
            include=[],
        )
        vector_count = len(got.get("ids") or [])
        return {
            "document_id": document_id,
            "expected_chunks": expected_chunk_count,
            "chroma_vectors": vector_count,
            "consistent": vector_count == expected_chunk_count,
        }
