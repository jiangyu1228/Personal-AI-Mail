from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import ArgumentError

_DEFAULT_JWT_SECRET = "change-me-in-production-use-at-least-32-chars-secret"
_DEFAULT_MASTER_KEY = "ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg="
_DEFAULT_DB_PASSWORD = "mailos_dev_password"


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Personal AI Mail OS"
    app_env: str = "development"
    debug: bool = True

    database_url: str = "postgresql+psycopg://mailos:mailos_dev_password@localhost:5432/mailos"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret_key: str = "change-me-in-production-use-at-least-32-chars-secret"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7
    auth_allow_self_register: bool = False

    credentials_master_key: str = "ZmDfcTF7_60GrrY167zsiPd67pEvs0aGOv2oasOM1Pg="
    credentials_key_version: int = 1

    storage_base_dir: Path = Path("./data/storage")
    log_file: Path | None = None

    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]

    qq_imap_host: str = "imap.qq.com"
    qq_imap_port: int = 993
    gmail_imap_host: str = "imap.gmail.com"
    gmail_imap_port: int = 993
    imap_timeout_seconds: float = 20.0
    qq_smtp_host: str = "smtp.qq.com"
    qq_smtp_port: int = 465
    gmail_smtp_host: str = "smtp.gmail.com"
    gmail_smtp_port: int = 465
    gmail_smtp_use_starttls: bool = False
    smtp_timeout_seconds: float = 20.0

    sync_batch_size: int = 25
    sync_default_months: int = 3
    sync_scheduler_enabled: bool = False
    sync_interval_minutes: int = 1
    sync_interval_seconds: int | None = Field(default=None, ge=30)

    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 30.0
    llm_max_input_chars: int = 8000
    ai_auto_analyze_after_sync: bool = True

    google_oauth_client_id: str = ""
    google_oauth_client_secret: str = ""
    google_oauth_redirect_uri: str = "http://localhost:8000/accounts/gmail/oauth/callback"
    google_oauth_frontend_redirect: str = "http://localhost:3000/accounts"
    google_oauth_scopes: str = "openid email https://www.googleapis.com/auth/gmail.modify"
    google_oauth_state_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    google_oauth_timeout_seconds: float = Field(default=20.0, gt=0)
    outbound_http_proxy: str | None = None

    @field_validator("sync_interval_seconds", mode="before")
    @classmethod
    def _parse_optional_sync_interval(cls, value: object) -> object:
        """Compose 传入空值时沿用分钟间隔。"""
        return None if value == "" else value

    @field_validator("outbound_http_proxy", mode="before")
    @classmethod
    def _parse_optional_outbound_proxy(cls, value: object) -> object:
        """空字符串代理配置视为未启用代理。"""
        if isinstance(value, str):
            cleaned = value.strip()
            return cleaned or None
        return value

    @model_validator(mode="after")
    def _validate_production_secrets(self) -> "Settings":
        """生产环境下强制禁止使用仓库默认占位密钥及默认或空数据库口令。"""
        if self.app_env.strip().lower() == "production":
            if self.jwt_secret_key == _DEFAULT_JWT_SECRET or len(self.jwt_secret_key) < 32:
                raise ValueError(
                    "JWT_SECRET_KEY must be overridden with a strong secret (>=32 chars) in production"
                )
            if self.credentials_master_key == _DEFAULT_MASTER_KEY:
                raise ValueError(
                    "CREDENTIALS_MASTER_KEY must be overridden with a fresh Fernet key in production"
                )
            try:
                db_url = make_url(self.database_url)
            except ArgumentError as exc:
                raise ValueError(
                    "DATABASE_URL must be a valid database URL in production"
                ) from exc
            if db_url.get_backend_name() in {"postgresql", "postgres"}:
                if (
                    not db_url.password
                    or not db_url.password.strip()
                    or db_url.password == _DEFAULT_DB_PASSWORD
                ):
                    raise ValueError(
                        "DATABASE_URL must specify a strong non-default password in production"
                    )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
