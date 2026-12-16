"""Infrastructure settings and secrets, read from environment / .env.

Behaviour settings (intervals, thresholds, rules) are NOT here; they live in
config/monitoring.yaml and can be changed at runtime (see runtime_config.py).
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # prod unless told otherwise: a server started without ENV must refuse the dev secrets (backend/.env sets dev)
    env: Literal["dev", "staging", "prod", "test"] = "prod"
    public_url: str = "http://localhost:8000"

    database_url: str = f"sqlite+aiosqlite:///{(BACKEND_DIR / 'dev.db').as_posix()}"
    redis_url: str | None = None  # None -> in-process pub/sub (single worker dev mode)

    # Runtime config file
    config_path: Path = BACKEND_DIR / "config" / "monitoring.yaml"
    config_watch_seconds: float = 5.0

    # Security
    jwt_secret: str = "dev-only-change-me-dev-only-change-me"
    jwt_expire_minutes: int = 60 * 12
    screenshot_key: str = Field(
        default="ZGV2LW9ubHktc2NyZWVuc2hvdC1rZXktMzJieXRlcyE=",
        description="base64 of 32 random bytes (AES-256-GCM)",
    )
    screenshot_dir: Path = BACKEND_DIR / "data" / "screenshots"
    signed_url_seconds: int = 600
    max_screenshot_bytes: int = 5 * 1024 * 1024

    # CRM
    crm_mode: Literal["api", "db", "fake"] = "fake"
    crm_base_url: str = ""
    crm_api_key: str = ""
    crm_db_url: str = ""
    crm_timeout_seconds: float = 10.0
    crm_inbound_api_key: str = "dev-crm-key"  # key the CRM uses to call us
    crm_sso_secret: str = "dev-sso-secret-change-me-dev-sso-secret"

    # Process layout
    run_scheduler_in_api: bool = True  # dev: one process runs API + scheduled jobs

    def check_production_secrets(self) -> None:
        """Refuse to run in prod/staging with development defaults."""
        if self.env not in ("prod", "staging"):
            return
        defaults = Settings.model_fields
        weak = [
            name
            for name in ("jwt_secret", "screenshot_key", "crm_inbound_api_key", "crm_sso_secret")
            if getattr(self, name) == defaults[name].default or "CHANGE_ME" in str(getattr(self, name))
        ]
        if self.crm_mode == "fake":
            weak.append("crm_mode (fake)")
        if self.database_url.startswith("sqlite"):
            weak.append("database_url (sqlite)")
        if weak:
            raise RuntimeError(f"Refusing to start in {self.env}: set real values for {', '.join(weak)}")


@lru_cache
def get_settings() -> Settings:
    return Settings()
