"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for NotifyFlow (extended incrementally per milestone)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_name: str = "notifyflow"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"
    max_event_payload_bytes: int = 65536

    # PostgreSQL (T-2)
    database_url: str = (
        "postgresql+asyncpg://notifyflow:notifyflow_dev_password@localhost:5432/notifyflow"
    )
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # Redis (T-2 / T-8 / T-14)
    redis_url: str = "redis://localhost:6379/0"
    redis_stream_maxlen: int = 100000
    redis_consumer_claim_idle_ms: int = 30000
    redis_block_ms: int = 2000

    # Worker concurrency (T-14)
    worker_concurrency: int = 4

    # Outbox relay & scheduler (T-8 / T-28)
    outbox_poll_interval_seconds: float = 0.5
    outbox_batch_size: int = 100
    scheduler_poll_interval_seconds: float = 1.0
    scheduler_batch_size: int = 100

    # Rules & preferences (T-9 / T-10)
    rules_config_path: str = "config/rules/default.yaml"
    default_preference_missing_policy: Literal["allow_transactional", "allow_all", "deny_all"] = (
        "allow_transactional"
    )

    # Retries & rate limits (T-18 / T-19 / T-21)
    retry_max_attempts: int = 5
    retry_base_delay_seconds: float = 2.0
    retry_max_delay_seconds: float = 300.0
    retry_jitter_enabled: bool = True
    webhook_rate_limit_per_min: int = 60
    email_rate_limit_per_min: int = 600

    # Email / SMTP (T-16 / T-17 / T-27)
    email_provider_primary: Literal["smtp", "mock_email"] = "smtp"
    email_provider_fallback: Literal["none", "mock_email"] = "none"
    circuit_breaker_failure_threshold: int = 5
    circuit_breaker_cooldown_seconds: float = 30.0
    smtp_host: str = "localhost"
    smtp_port: int = 1025
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = False
    email_from_address: str = "noreply@notifyflow.local"
    email_timeout_seconds: float = 10.0

    # Webhooks & security (T-22)
    webhook_secret_encryption_key: str = ""
    webhook_allowed_private_hosts: str = "localhost,127.0.0.1,webhook-sink"
    webhook_timeout_seconds: float = 10.0

    # Observability (T-30 / T-31)
    prometheus_enabled: bool = True
    prometheus_metrics_path: str = "/metrics"
    worker_metrics_port: int = 9101
    otel_enabled: bool = False
    otel_service_name: str = "notifyflow"
    otel_exporter_otlp_endpoint: str = "http://localhost:4317"

    # Health probes (T-2)
    health_check_timeout_seconds: float = 2.0

    @property
    def allowed_private_hosts_set(self) -> frozenset[str]:
        """Return normalized dev-only SSRF private-host allow-list entries."""
        return frozenset(
            host.strip().lower()
            for host in self.webhook_allowed_private_hosts.split(",")
            if host.strip()
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
