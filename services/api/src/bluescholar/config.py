"""Settings, read from environment variables or a .env file (see .env.example)."""

from __future__ import annotations

import base64
import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Monorepo root (supabase/ migrations, .env, .data/). Override with REPO_ROOT for non-editable installs (Docker).
REPO_ROOT = Path(os.environ.get("REPO_ROOT") or Path(__file__).resolve().parents[4])


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", str(REPO_ROOT / ".env")), extra="ignore")

    env: str = Field("dev", description="dev | test | prod")

    # Database: one DSN per DB role (Data layer -> Access model). In dev both may
    # point at the same superuser DSN; `bluescholar db create-login-roles` makes real ones.
    database_url_api: str = "postgresql://postgres@localhost:5432/bluescholar"
    database_url_worker: str | None = None
    database_url_reporting: str | None = None  # bs_reporting: attainment + exports reads
    database_url_owner: str | None = None  # migrations only (bs_owner / postgres)
    db_pool_max: int = 16

    # Auth
    supabase_url: str | None = None
    supabase_jwt_secret: str | None = None          # HS256 secret of the Supabase project
    supabase_service_role_key: str | None = None    # storage signing only, never DB access
    dev_auth: bool = Field(False, description="Accept `X-Dev-User: <app_user_id>` instead of a JWT (dev/CLI only)")

    # Files: `local` keeps objects under storage_dir and signs URLs itself; `supabase` uses Storage.
    storage_backend: str = "local"
    storage_dir: Path = REPO_ROOT / ".data" / "storage"
    storage_bucket: str = "bluescholar"
    public_base_url: str = "http://localhost:8000"

    # Secrets. master_key wraps per-institution data keys for BYOK LLM keys;
    # qr_signing_key signs cover-sheet QR codes. 32 bytes, base64.
    # Required in prod. In dev/test, random keys are generated once and kept in
    # .data/dev-keys.json (gitignored) so encrypted values survive restarts.
    master_key: str | None = None
    qr_signing_key: str | None = None

    # LLM
    llm_fake: bool = Field(False, description="Use the deterministic offline provider (CLI demo, tests)")
    llm_max_in_flight: int = 8
    llm_timeout_seconds: float = 120

    # LangSmith tracing (ai/tracing.py). Off unless both are set.
    langsmith_tracing: bool = False
    langsmith_api_key: str | None = None
    langsmith_project: str = "bluescholar"
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_hide_content: bool = Field(False, description="Send only timings/tokens/metadata, no prompts or outputs")

    # LangSmith Studio (`langgraph dev`): college whose BYOK key, budget and prices a Studio run uses
    # when the run does not set configurable.institution_id. Default: seed college A.
    studio_institution_id: str = "00000000-0000-7000-8000-0000000000a1"

    # Jobs
    run_jobs_in_api: bool = True
    job_concurrency: int = 8
    booklet_pages: int = 8

    # Integrations
    resend_api_key: str | None = None
    email_from: str = "BlueScholar <noreply@bluescholar.example>"
    sentry_dsn: str | None = None

    @property
    def worker_dsn(self) -> str:
        return self.database_url_worker or self.database_url_api

    @property
    def reporting_dsn(self) -> str:
        return self.database_url_reporting or self.worker_dsn

    @property
    def owner_dsn(self) -> str:
        return self.database_url_owner or self.database_url_api

    @property
    def master_key_bytes(self) -> bytes:
        return _key(self.master_key or self._dev_key("master_key"))

    @property
    def qr_key_bytes(self) -> bytes:
        return _key(self.qr_signing_key or self._dev_key("qr_signing_key"))

    def _dev_key(self, name: str) -> str:
        if self.env == "prod":
            raise RuntimeError(f"{name.upper()} must be set in prod (32 random bytes, base64)")
        import json

        path = REPO_ROOT / ".data" / "dev-keys.json"
        keys = json.loads(path.read_text()) if path.exists() else {}
        if name not in keys:
            keys[name] = base64.b64encode(os.urandom(32)).decode()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(keys))
            path.chmod(0o600)
        return keys[name]


def _key(value: str) -> bytes:
    raw = base64.b64decode(value)
    if len(raw) != 32:
        raise ValueError("keys must be 32 bytes, base64-encoded")
    return raw


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings(**overrides: object) -> Settings:
    """Used by the CLI to apply flags before anything reads settings."""
    for k, v in overrides.items():
        if v is not None:
            os.environ[k.upper()] = str(v)
    get_settings.cache_clear()
    return get_settings()
