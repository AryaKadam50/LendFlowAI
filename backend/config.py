"""Environment-based settings for the LendFlow AI backend."""
from functools import lru_cache
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "LendFlow AI"
    app_version: str = "2.0.0"
    api_v1_prefix: str = "/api/v1"
    debug: bool = False
    log_level: str = "INFO"

    # LLM Provider configuration (local-first via Ollama)
    llm_provider: str = Field(default="ollama", description="ollama | openai | mock")
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2:3b"
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = 2

    # Optional cloud fallback
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # OCR & Document Processing
    ocr_language: str = "eng"
    max_file_size_mb: int = 20
    upload_dir: str = "./uploads"
    low_confidence_threshold: float = 0.70
    allowed_extensions: List[str] = [".pdf", ".png", ".jpg", ".jpeg", ".tiff"]

    # RAG & Policy Corpus (Persistent local ChromaDB)
    policy_corpus_dir: str = "./data/policies"
    chroma_persist_dir: str = "./chroma_db"

    # CORS
    cors_origins: List[str] = ["http://localhost:5173", "http://localhost:3000"]


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
