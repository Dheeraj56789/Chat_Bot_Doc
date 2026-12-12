"""Application settings loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field, computed_field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime configuration for DocuMind."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_env: str = Field(default="development")
    app_name: str = Field(default="DocuMind")
    app_secret_key: str = Field(default="dev-insecure-secret-change-in-production-64chars-minimum")
    app_host: str = Field(default="0.0.0.0")
    app_port: int = Field(default=8000)
    cors_origins: str = Field(default="http://localhost:8000,http://127.0.0.1:8000")
    cookie_secure: bool = Field(default=False)
    cookie_samesite: str = Field(default="lax")

    # Auth & Security
    jwt_algorithm: str = Field(default="HS256")
    jwt_access_token_expire_minutes: int = Field(default=30, ge=1, le=1440)
    jwt_refresh_token_expire_days: int = Field(default=7, ge=1, le=90)
    login_rate_limit_max_attempts: int = Field(default=10, ge=1)
    login_rate_limit_window_seconds: int = Field(default=300, ge=10)

    # MySQL 8.4
    mysql_host: str = Field(default="localhost")
    mysql_port: int = Field(default=3306)
    mysql_database: str = Field(default="documind")
    mysql_user: str = Field(default="documind_user")
    mysql_password: str = Field(default="change_me_strong_db_password")
    database_url: str | None = Field(default=None)

    # Redis & Celery
    redis_url: str = Field(default="redis://localhost:6379/0")
    celery_broker_url: str = Field(default="redis://localhost:6379/1")
    celery_result_backend: str = Field(default="redis://localhost:6379/2")

    # ChromaDB
    chroma_host: str = Field(default="localhost")
    chroma_port: int = Field(default=8000)
    chroma_ssl: bool = Field(default=False)
    chroma_auth_token: str = Field(default="")
    chroma_collection_prefix: str = Field(default="documind_ws")

    # Google Gemini API
    google_api_key: str = Field(default="")
    gemini_api_key: str = Field(default="")
    gemini_chat_model: str = Field(default="gemini-4-hydrogen")
    gemini_fallback_chat_models: str = Field(
        default="gemini-2.5-flash,gemini-2.5-flash-lite,gemini-3-flash-preview"
    )
    gemini_embedding_model: str = Field(default="gemini-embedding-2")
    gemini_fallback_embedding_model: str = Field(default="gemini-embedding-001")
    gemini_request_timeout_seconds: int = Field(default=60, ge=5, le=300)
    gemini_max_retries: int = Field(default=3, ge=0, le=10)

    # Storage & Document Processing
    upload_directory: str = Field(default="./storage/uploads")
    max_upload_mb: int = Field(default=25, ge=1, le=200)
    max_document_pages: int = Field(default=250, ge=1, le=5000)
    ocr_enabled: bool = Field(default=True)
    tesseract_cmd: str = Field(default="")
    chunk_size: int = Field(default=1000, ge=100, le=8000)
    chunk_overlap: int = Field(default=150, ge=0, le=2000)
    chunking_strategy: str = Field(default="recursive")

    # Retrieval & RAG
    retrieval_top_k: int = Field(default=6, ge=1, le=30)
    retrieval_fetch_k: int = Field(default=18, ge=1, le=100)
    retrieval_min_relevance: float = Field(default=0.28, ge=0.0, le=1.0)
    retrieval_use_mmr: bool = Field(default=True)
    hybrid_retrieval_enabled: bool = Field(default=True)
    reranker_enabled: bool = Field(default=False)
    reranker_model: str = Field(default="cross-encoder/ms-marco-MiniLM-L-6-v2")
    conversation_history_window: int = Field(default=8, ge=1, le=50)
    ragas_enabled: bool = Field(default=False)

    @field_validator("chunk_overlap")
    @classmethod
    def validate_overlap(cls, v: int, info: Any) -> int:
        chunk_size = info.data.get("chunk_size", 1000)
        if v >= chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return v

    @computed_field
    @property
    def effective_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return (
            f"mysql+pymysql://{self.mysql_user}:{self.mysql_password}"
            f"@{self.mysql_host}:{self.mysql_port}/{self.mysql_database}?charset=utf8mb4"
        )

    @computed_field
    @property
    def effective_gemini_api_key(self) -> str:
        return (self.gemini_api_key or self.google_api_key or "").strip()

    @computed_field
    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @computed_field
    @property
    def fallback_chat_models_list(self) -> list[str]:
        return [m.strip() for m in self.gemini_fallback_chat_models.split(",") if m.strip()]

    @computed_field
    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @computed_field
    @property
    def upload_path(self) -> Path:
        path = Path(self.upload_directory).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
