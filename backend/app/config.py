from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", BACKEND_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "development"
    provider_mode: Literal["mock", "live"] = "mock"

    # Safety gates — ALL OFF by default
    live_publish: bool = False
    auto_collect: bool = False
    trend_import_enabled: bool = False
    auto_publish: bool = False

    # Loopback-only defaults
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    allowed_origins: str = ""  # Comma-separated explicit external HTTPS origins (e.g. tunnel URL)

    # Local SQLite database (must remain outside Google Drive sync folder)
    database_url: str = "sqlite:///./data/dealpilot_dev.db"

    # Trend inbox (Google Drive for desktop local sync folder for live mode)
    trend_inbox_dir: str = ""
    trend_poll_seconds: int = Field(default=300, ge=30, le=3600)
    worker_poll_seconds: int = Field(default=5, ge=1, le=300)

    # Secret placeholders (never exposed in API responses or logs)
    session_secret: str = ""
    admin_login: str = ""
    admin_password_hash: str = ""
    # Toss Sharelink Official API (Phase 2+: live calls OFF until fixed IP & approval)
    toss_live_enabled: bool = False
    toss_token_url: str = "https://oauth2.cert.toss.im/token"
    toss_api_base: str = "https://sharelink.toss.im/openapi"
    toss_local_rps: float = Field(default=1.0, gt=0.0, le=50.0)
    toss_daily_link_limit: int = Field(default=20, ge=1, le=50000)
    toss_daily_product_limit: int = Field(default=200, ge=1, le=50000)
    toss_access_key: str = ""
    toss_secret_key: str = ""
    toss_publisher_id: str = ""
    threads_app_id: str = ""
    threads_app_secret: str = ""
    threads_user_id: str = ""
    threads_access_token: str = ""
    threads_api_base: str = "https://graph.threads.net/v1.0"
    threads_redirect_uri: str = ""

    # Google Drive API (OAuth2) PDF ingestion
    google_drive_client_id: str = ""
    google_drive_client_secret: str = ""
    google_drive_redirect_uri: str = "http://127.0.0.1:8000/api/v1/drive/oauth/callback"
    google_drive_accounts_file: str = "./data/gdrive_accounts.json"

    # Naver Shopping Search Open API (internal price reference only; free 25,000/day)
    naver_client_id: str = ""
    naver_client_secret: str = ""

    @model_validator(mode="after")
    def validate_safety_gates(self) -> Settings:
        if self.provider_mode == "mock" and (self.live_publish or self.auto_publish):
            raise ValueError("LIVE_PUBLISH and AUTO_PUBLISH cannot be enabled in mock mode.")
        if self.provider_mode == "live" and self.live_publish:
            missing = [
                name
                for name, val in (
                    ("THREADS_USER_ID", self.threads_user_id),
                    ("THREADS_ACCESS_TOKEN", self.threads_access_token),
                    ("THREADS_API_BASE", self.threads_api_base),
                )
                if not val.strip()
            ]
            if missing:
                raise ValueError(
                    f"LIVE_PUBLISH requires configured credentials: {', '.join(missing)}"
                )
        return self

    def resolved_database_url(self) -> str:
        """Resolve relative sqlite:///./... URLs independently of current working directory."""
        prefix = "sqlite:///./"
        if self.database_url.startswith(prefix):
            rel = self.database_url[len(prefix) :]
            abs_path = (PROJECT_ROOT / rel).resolve()
            return f"sqlite:///{abs_path.as_posix()}"
        return self.database_url

    def sqlite_file_path(self) -> Path | None:
        resolved = self.resolved_database_url()
        if resolved.startswith("sqlite:///") and ":memory:" not in resolved:
            return Path(resolved[len("sqlite:///") :])
        return None

    def allowed_origins_set(self) -> set[str]:
        return {o.strip().rstrip("/") for o in self.allowed_origins.split(",") if o.strip()}

    def resolved_drive_accounts_file(self) -> Path:
        raw = self.google_drive_accounts_file.strip() or "./data/gdrive_accounts.json"
        p = Path(raw)
        if not p.is_absolute():
            return (PROJECT_ROOT / p).resolve()
        return p

    def public_safety_flags(self) -> dict[str, object]:
        return {
            "app_env": self.app_env,
            "provider_mode": self.provider_mode,
            "simulation_mode": self.provider_mode == "mock" or not self.live_publish,
            "live_publish": self.live_publish,
            "auto_collect": self.auto_collect,
            "trend_import_enabled": self.trend_import_enabled,
            "auto_publish": self.auto_publish,
            "trend_inbox_configured": bool(self.trend_inbox_dir.strip()),
            "trend_poll_seconds": self.trend_poll_seconds,
            "worker_poll_seconds": self.worker_poll_seconds,
            "toss_live_enabled": self.toss_live_enabled,
            "toss_local_rps": self.toss_local_rps,
            "toss_daily_link_limit": self.toss_daily_link_limit,
            "toss_daily_product_limit": self.toss_daily_product_limit,
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
