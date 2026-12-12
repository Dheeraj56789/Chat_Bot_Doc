"""Google Gemini embedding integration via LangChain with capability inspection and retries."""

from dataclasses import dataclass
import logging
import os
from typing import Iterable

from google import genai
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from tenacity import (
    before_sleep_log,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.core.config import get_settings
from app.core.exceptions import ExternalServiceError

logger = logging.getLogger(__name__)


@dataclass
class EmbeddingCapability:
    model_name: str
    supports_task_type: bool
    available: bool
    reason: str = ""


def _is_retryable_provider_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    retry_tokens = ("429", "rate limit", "quota", "resource_exhausted", "503", "500", "timeout")
    return any(tok in msg for tok in retry_tokens)


class GeminiEmbeddingService:
    """Manages Gemini document & query embeddings with fallback, batching, and retry logic."""

    def __init__(self, model_name: str | None = None, api_key: str | None = None) -> None:
        self.settings = get_settings()
        self.api_key = (api_key or self.settings.effective_gemini_api_key).strip()
        self.requested_model = model_name or self.settings.gemini_embedding_model
        self._resolved_capability: EmbeddingCapability | None = None

    def _require_api_key(self) -> str:
        if not self.api_key:
            raise ExternalServiceError(
                "Gemini API key is not configured. Set GEMINI_API_KEY or GOOGLE_API_KEY."
            )
        # Ensure LangChain/google-genai sees the configured key on server side only.
        os.environ.setdefault("GOOGLE_API_KEY", self.api_key)
        return self.api_key

    def inspect_model_capabilities(self, candidate_model: str) -> EmbeddingCapability:
        """Query Gemini API model metadata when available to verify embedding & task_type support."""
        api_key = self._require_api_key()
        normalized = candidate_model.removeprefix("models/")
        supports_task_type = normalized.startswith("gemini-embedding") or normalized.startswith(
            "text-embedding"
        )
        try:
            client = genai.Client(api_key=api_key)
            models = list(client.models.list())
            available_names = {
                (m.name or "").removeprefix("models/")
                for m in models
            }
            if normalized in available_names:
                return EmbeddingCapability(
                    model_name=normalized,
                    supports_task_type=supports_task_type,
                    available=True,
                )
            return EmbeddingCapability(
                model_name=normalized,
                supports_task_type=supports_task_type,
                available=False,
                reason=f"Model '{normalized}' not listed for this API key.",
            )
        except Exception as exc:
            logger.warning(
                "Could not list Gemini embedding models (%s); attempting direct call check.", exc
            )
            return EmbeddingCapability(
                model_name=normalized,
                supports_task_type=supports_task_type,
                available=True,
                reason="Model list unavailable; deferred to direct API call.",
            )

    def resolve_capability(self) -> EmbeddingCapability:
        """Select configured embedding model or compatible fallback if unavailable."""
        if self._resolved_capability is not None:
            return self._resolved_capability

        primary = self.inspect_model_capabilities(self.requested_model)
        if primary.available:
            self._resolved_capability = primary
            return primary

        fallback_name = self.settings.gemini_fallback_embedding_model
        if fallback_name and fallback_name != self.requested_model:
            fallback = self.inspect_model_capabilities(fallback_name)
            if fallback.available:
                logger.warning(
                    "Embedding model '%s' unavailable (%s); falling back to '%s'.",
                    self.requested_model,
                    primary.reason,
                    fallback.model_name,
                )
                self._resolved_capability = fallback
                return fallback

        # Default back to requested model so provider error surfaces clearly if invalid
        self._resolved_capability = EmbeddingCapability(
            model_name=self.requested_model.removeprefix("models/"),
            supports_task_type=primary.supports_task_type,
            available=False,
            reason=primary.reason,
        )
        return self._resolved_capability

    def _build_client(self, model_name: str, task_type: str | None = None) -> GoogleGenerativeAIEmbeddings:
        api_key = self._require_api_key()
        full_name = model_name if model_name.startswith("models/") else f"models/{model_name}"
        kwargs: dict = {
            "model": full_name,
            "google_api_key": api_key,
        }
        if task_type:
            kwargs["task_type"] = task_type
        return GoogleGenerativeAIEmbeddings(**kwargs)

    def embed_documents(
        self,
        texts: list[str],
        *,
        batch_size: int = 32,
    ) -> tuple[list[list[float]], str]:
        """Generate document embeddings in batches with exponential backoff retry."""
        if not texts:
            cap = self.resolve_capability()
            return [], cap.model_name

        cap = self.resolve_capability()
        task_type = "RETRIEVAL_DOCUMENT" if cap.supports_task_type else None
        client = self._build_client(cap.model_name, task_type=task_type)

        @retry(
            reraise=True,
            stop=stop_after_attempt(max(1, self.settings.gemini_max_retries + 1)),
            wait=wait_exponential(multiplier=1, min=1, max=20),
            retry=retry_if_exception(_is_retryable_provider_error),
            before_sleep=before_sleep_log(logger, logging.WARNING),
        )
        def _embed_batch(batch: list[str]) -> list[list[float]]:
            return client.embed_documents(batch)

        vectors: list[list[float]] = []
        for idx in range(0, len(texts), batch_size):
            batch = texts[idx : idx + batch_size]
            try:
                batch_vectors = _embed_batch(batch)
            except Exception as exc:
                logger.error("Gemini document embedding failed on model %s: %s", cap.model_name, exc)
                raise ExternalServiceError(
                    f"Failed to generate document embeddings with model '{cap.model_name}'."
                ) from exc
            vectors.extend(batch_vectors)

        logger.info(
            "Generated %d document embeddings using model=%s dim=%s",
            len(vectors),
            cap.model_name,
            len(vectors[0]) if vectors else 0,
        )
        return vectors, cap.model_name

    def embed_query(self, query: str) -> tuple[list[float], str]:
        """Generate query embedding with task_type=RETRIEVAL_QUERY when supported."""
        cap = self.resolve_capability()
        task_type = "RETRIEVAL_QUERY" if cap.supports_task_type else None
        client = self._build_client(cap.model_name, task_type=task_type)

        @retry(
            reraise=True,
            stop=stop_after_attempt(max(1, self.settings.gemini_max_retries + 1)),
            wait=wait_exponential(multiplier=1, min=1, max=20),
            retry=retry_if_exception(_is_retryable_provider_error),
            before_sleep=before_sleep_log(logger, logging.WARNING),
        )
        def _embed_one(text: str) -> list[float]:
            return client.embed_query(text)

        try:
            vector = _embed_one(query)
        except Exception as exc:
            logger.error("Gemini query embedding failed on model %s: %s", cap.model_name, exc)
            raise ExternalServiceError(
                f"Failed to generate query embedding with model '{cap.model_name}'."
            ) from exc
        return vector, cap.model_name


def validate_embedding_dimensions(
    expected_dim: int | None,
    vectors: Iterable[list[float]],
) -> int:
    """Ensure every vector has identical dimensionality matching workspace collection."""
    detected: int | None = expected_dim
    for vec in vectors:
        dim = len(vec)
        if dim == 0:
            raise ExternalServiceError("Received zero-length embedding vector from provider.")
        if detected is None:
            detected = dim
        elif dim != detected:
            raise ExternalServiceError(
                f"Embedding dimension mismatch: expected {detected}, got {dim}. Re-index workspace."
            )
    if detected is None:
        raise ExternalServiceError("No embedding vectors produced.")
    return detected
