"""Environment configuration and fail-fast secret validation."""

from functools import lru_cache
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Core runtime
    app_env: Literal["dev", "prod", "test"] = "dev"
    port: int = Field(default=8000, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    cors_allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Database
    database_url: SecretStr
    db_pool_size: int = Field(default=10, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)

    # TMS (configured now; client implemented in Stage 3)
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    default_tms_api_key: SecretStr | None = None
    tms_rpm_limit: int = Field(default=26, ge=1, le=30)
    poller_rpm_limit: int = Field(default=10, ge=1, le=26)

    # Secrets & crypto
    encryption_key: SecretStr
    tenant_key_pepper: SecretStr
    ops_api_key: SecretStr
    ops_admin_key: SecretStr
    webhook_secret: SecretStr | None = None

    # Feature flags & kill-switches
    enable_eval_hooks: bool = False
    enable_demo_helpers: bool = False
    enable_background_tasks: bool = False
    enable_poller: bool = False
    disable_auto_writeback: bool = False

    # LLM adapter
    llm_provider: Literal["mock", "gemini", "openai"] = "mock"
    gemini_api_key: SecretStr | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_input_usd_per_m: float = Field(default=0.0, ge=0.0)
    gemini_output_usd_per_m: float = Field(default=0.0, ge=0.0)
    usd_to_inr: float = Field(default=85.0, gt=0.0)
    msg_cost_inr: float = Field(default=0.0, ge=0.0)

    # Reminder timers
    reminder_after_minutes: int = Field(default=30, ge=1)
    escalate_after_minutes: int = Field(default=60, ge=1)

    @model_validator(mode="after")
    def validate_secrets(self) -> "Settings":
        db_url = self.database_url.get_secret_value().strip()
        if not db_url.startswith(("postgresql+asyncpg://", "postgresql://", "postgres://")):
            raise ValueError(
                "DATABASE_URL must use postgresql+asyncpg://, postgresql://, or postgres://"
            )

        enc_raw = self.encryption_key.get_secret_value().strip()
        if not enc_raw:
            raise ValueError("ENCRYPTION_KEY is required")
        for key in (k.strip() for k in enc_raw.split(",") if k.strip()):
            try:
                Fernet(key.encode("utf-8"))
            except Exception as exc:
                raise ValueError("ENCRYPTION_KEY contains an invalid Fernet key") from exc

        pepper = self.tenant_key_pepper.get_secret_value().strip()
        ops_key = self.ops_api_key.get_secret_value().strip()
        admin_key = self.ops_admin_key.get_secret_value().strip()

        if not pepper or not ops_key or not admin_key:
            raise ValueError("TENANT_KEY_PEPPER, OPS_API_KEY, and OPS_ADMIN_KEY are required")

        if self.app_env == "prod":
            for name, val in (
                ("TENANT_KEY_PEPPER", pepper),
                ("OPS_API_KEY", ops_key),
                ("OPS_ADMIN_KEY", admin_key),
            ):
                if len(val) < 32:
                    raise ValueError(f"{name} must be at least 32 characters when APP_ENV=prod")
            if ops_key == admin_key:
                raise ValueError("OPS_API_KEY and OPS_ADMIN_KEY must differ when APP_ENV=prod")
            if "local_dev_password" in db_url:
                raise ValueError("DATABASE_URL must not use default dev password in prod")

        if self.llm_provider == "gemini" and not (
            self.gemini_api_key and self.gemini_api_key.get_secret_value().strip()
        ):
            raise ValueError("GEMINI_API_KEY is required when LLM_PROVIDER=gemini")

        if self.poller_rpm_limit >= self.tms_rpm_limit and self.tms_rpm_limit > 1:
            raise ValueError("POLLER_RPM_LIMIT must be strictly less than TMS_RPM_LIMIT")

        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
