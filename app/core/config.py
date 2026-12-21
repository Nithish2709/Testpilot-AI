"""Application configuration powered by pydantic-settings."""

from functools import lru_cache
from pathlib import Path
from typing import List, Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """Central configuration loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "TestPilot AI API"
    app_version: str = "1.0.0"
    app_env: str = "development"
    app_debug: bool = False
    api_v1_prefix: str = "/api/v1"

    # Database
    database_url: Optional[str] = None
    test_database_url: Optional[str] = None
    db_user: str = "postgres"
    db_password: str = "2796"
    db_host: str = "localhost"
    db_port: int = 5432
    db_name: str = "testpilot_ai"

    # Security & Auth
    jwt_secret_key: str = Field(default="dev-only-change-in-production-32-bytes-minimum-key")
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7

    cors_origins: str = "http://localhost:3000,http://localhost:5173"
    max_request_size_bytes: int = 2_097_152  # 2 MiB
    rate_limit_requests: int = 120
    rate_limit_window_seconds: int = 60
    ssrf_allow_private_in_tests: bool = False
    evidence_root_dir: Optional[str] = None
    evidence_retention_days: int = Field(default=30, ge=0, le=3650)
    evidence_cleanup_enabled: bool = True
    evidence_cleanup_batch_size: int = Field(default=100, ge=1, le=1000)
    report_export_root_dir: Optional[str] = None
    report_export_retention_days: int = Field(default=30, ge=0, le=3650)
    report_export_cleanup_enabled: bool = True
    report_export_cleanup_batch_size: int = Field(default=100, ge=1, le=1000)

    # Redis & Celery
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"
    celery_task_always_eager: bool = True
    celery_task_time_limit: int = 300

    # Multi-Provider AI Gateway
    openrouter_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    sarvam_api_key: Optional[str] = None

    ai_primary_provider: str = "openrouter"
    ai_provider_order: str = "openrouter,groq,sarvam"

    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    sarvam_base_url: str = "https://api.sarvam.ai/v1"

    openrouter_model: str = "meta-llama/llama-3.3-70b-instruct:free"
    groq_model: str = "llama-3.3-70b-versatile"
    sarvam_model: str = "sarvam-105b"

    ai_max_retries: int = 2
    ai_provider_timeout: float = 45.0
    ai_total_request_timeout: float = 120.0
    ai_fallback_enabled: bool = True
    ai_circuit_breaker_threshold: int = 3
    ai_circuit_breaker_cooldown_seconds: int = 60
    ai_retry_base_delay: float = 0.5
    ai_retry_max_delay: float = 8.0

    @property
    def effective_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return (
            f"postgresql+psycopg2://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def cors_origins_list(self) -> List[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def ai_provider_order_list(self) -> List[str]:
        items = [p.strip().lower() for p in self.ai_provider_order.split(",") if p.strip()]
        primary = self.ai_primary_provider.strip().lower()
        if primary and primary not in items:
            items.insert(0, primary)
        return items


@lru_cache()
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
