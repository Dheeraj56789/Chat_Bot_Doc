"""Configurable LangChain text chunking with deterministic identifiers."""

from dataclasses import dataclass
import hashlib
from typing import Iterator

from langchain_text_splitters import MarkdownTextSplitter, RecursiveCharacterTextSplitter

from app.core.config import get_settings
from app.services.extraction_service import ExtractedSection


@dataclass
class TextChunk:
    vector_id: str
    chunk_index: int
    content: str
    char_count: int
    document_id: str
    workspace_id: str
    owner_id: str
    filename: str
    page_number: int | None
    section_heading: str | None
    paragraph_index: int | None
    source_locator: str


def build_splitter(
    *,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    strategy: str | None = None,
) -> RecursiveCharacterTextSplitter:
    """Create a configured LangChain text splitter honoring strategy, size, and overlap."""
    settings = get_settings()
    size = chunk_size or settings.chunk_size
    overlap = settings.chunk_overlap if chunk_overlap is None else chunk_overlap
    if overlap >= size:
        overlap = max(0, size // 5)
    strat = (strategy or settings.chunking_strategy or "recursive").lower()

    if strat == "markdown":
        return MarkdownTextSplitter(chunk_size=size, chunk_overlap=overlap)
    if strat == "sentence":
        return RecursiveCharacterTextSplitter(
            chunk_size=size,
            chunk_overlap=overlap,
            separators=[". ", "? ", "! ", "\n\n", "\n", " ", ""],
            keep_separator=True,
        )
    return RecursiveCharacterTextSplitter(
        chunk_size=size,
        chunk_overlap=overlap,
        separators=["\n\n", "\n", ". ", "? ", "! ", "; ", ", ", " ", ""],
        keep_separator=False,
    )


def deterministic_vector_id(
    *,
    document_id: str,
    version_number: int,
    chunk_index: int,
    content: str,
) -> str:
    """Generate a deterministic, collision-resistant vector ID for idempotent indexing."""
    content_digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    raw = f"{document_id}:v{version_number}:{chunk_index}:{content_digest}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


def chunk_sections(
    sections: list[ExtractedSection],
    *,
    version_number: int = 1,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    strategy: str | None = None,
) -> list[TextChunk]:
    """Split extracted document sections into non-empty, metadata-preserving chunks."""
    splitter = build_splitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        strategy=strategy,
    )

    chunks: list[TextChunk] = []
    seen_hashes: set[str] = set()
    chunk_index = 0

    for section in sections:
        text = section.text.strip()
        if not text:
            continue

        split_texts = splitter.split_text(text)
        for piece in split_texts:
            cleaned = piece.strip()
            if not cleaned:
                continue
            # Deduplicate identical adjacent/exact-repeat blocks within the same locator
            dedup_key = hashlib.sha256(
                f"{section.source_locator}:{cleaned}".encode("utf-8")
            ).hexdigest()
            if dedup_key in seen_hashes:
                continue
            seen_hashes.add(dedup_key)

            vec_id = deterministic_vector_id(
                document_id=section.document_id,
                version_number=version_number,
                chunk_index=chunk_index,
                content=cleaned,
            )
            chunks.append(
                TextChunk(
                    vector_id=vec_id,
                    chunk_index=chunk_index,
                    content=cleaned,
                    char_count=len(cleaned),
                    document_id=section.document_id,
                    workspace_id=section.workspace_id,
                    owner_id=section.owner_id,
                    filename=section.filename,
                    page_number=section.page_number,
                    section_heading=section.section_heading,
                    paragraph_index=section.paragraph_index,
                    source_locator=section.source_locator or (
                        f"Page {section.page_number}"
                        if section.page_number is not None
                        else f"Chunk {chunk_index + 1}"
                    ),
                )
            )
            chunk_index += 1

    return chunks


def iter_chunk_batches(chunks: list[TextChunk], batch_size: int = 32) -> Iterator[list[TextChunk]]:
    """Yield slices of chunks to keep memory and API payloads bounded."""
    for start in range(0, len(chunks), batch_size):
        yield chunks[start : start + batch_size]
