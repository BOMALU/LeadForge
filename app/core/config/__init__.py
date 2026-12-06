"""Application configuration loaded from .env and environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized application settings for LeadForge AI."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "LeadForge AI"
    app_env: Literal["development", "production", "test"] = "development"
    dry_run: bool = True
    log_level: str = "INFO"
    data_dir: Path = Path("data")

    # Database
    database_url: str = "sqlite:///./data/leadforge.db"

    # API & UI
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    ui_port: int = 8501

    # Local LLM (Ollama - 4GB RAM / <3GB model mode)
    ollama_base_url: str = "http://localhost:11434"
    model_main: str = "qwen2.5:1.5b"
    model_fast: str = "qwen2.5:1.5b"
    ollama_model: str = "qwen2.5:1.5b"
    ollama_timeout_seconds: int = 120
    ollama_keep_alive: str = "2m"
    ollama_num_ctx: int = 2048

    # Search (pluggable: ddgs default, brave, searxng)
    search_provider: Literal["ddgs", "brave", "searxng"] = "ddgs"
    brave_api_key: str = ""
    searxng_base_url: str = "http://localhost:8080"
    searxng_timeout_seconds: int = 20

    # Email - Hostinger SMTP
    smtp_host: str = "smtp.hostinger.com"
    smtp_port: int = 465
    smtp_use_ssl: bool = True
    smtp_username: str = ""
    smtp_password: str = ""

    # Email - Hostinger IMAP
    imap_host: str = "imap.hostinger.com"
    imap_port: int = 993
    imap_username: str = ""
    imap_password: str = ""

    # Compliance & Safety
    sender_physical_address: str = "123 Business Ave, Suite 100, Austin, TX 78701"
    compliance_region: Literal["US", "EU", "CA"] = "US"
    user_agent: str = "LeadForgeAI/1.0 (+https://example.com/leadforge-bot)"
    global_daily_email_cap: int = Field(default=50, ge=1, le=500)
    warmup_enabled: bool = True
    warmup_start_limit: int = Field(default=5, ge=1)
    warmup_daily_increment: int = Field(default=5, ge=1)
    min_send_delay_seconds: int = Field(default=45, ge=0)
    max_send_delay_seconds: int = Field(default=120, ge=0)

    def ensure_data_dirs(self) -> None:
        """Create required local data subdirectories if missing."""
        for sub in ("", "campaigns", "raw_leads", "qualified_leads", "evidence", "exports"):
            target = self.data_dir / sub if sub else self.data_dir
            target.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    """Return cached Settings instance."""
    settings = Settings()
    settings.ensure_data_dirs()
    return settings
