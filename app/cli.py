"""LeadForge AI CLI entrypoint (`leadforge run`, `leadforge ui`, `leadforge init-db`)."""

import subprocess
import sys

import typer
import uvicorn

import app.db.models  # noqa: F401
from app.core.config import get_settings
from app.core.logging import setup_logging
from app.core.ops import backup_sqlite_db, run_doctor
from app.db.base import Base
from app.db.session import engine

cli = typer.Typer(help="LeadForge AI - Local-first lead generation and outreach CLI")


@cli.command("init-db")
def init_db() -> None:
    """Create database tables and ensure local data directories exist."""
    settings = get_settings()
    setup_logging(settings.log_level)
    settings.ensure_data_dirs()
    Base.metadata.create_all(bind=engine)
    typer.echo(f"Database initialized at {settings.database_url}")


@cli.command("doctor")
def doctor(offline: bool = typer.Option(False, help="Skip network/DNS checks")) -> None:
    """Check Python, RAM, disk, DB, Ollama, search provider, email config, and SPF/DMARC."""
    report = run_doctor(check_network=not offline)
    for c in report["checks"]:
        typer.echo(f"[{c['status'].upper()}] {c['name']}: {c['detail']}")


@cli.command("run")
def run_backend(
    host: str | None = typer.Option(None, help="Bind host"),
    port: int | None = typer.Option(None, help="Bind port"),
    reload: bool = typer.Option(False, help="Enable auto-reload for development"),
) -> None:
    """Backup SQLite DB, then launch the FastAPI backend and APScheduler."""
    settings = get_settings()
    setup_logging(settings.log_level)
    backup_path = backup_sqlite_db()
    if backup_path:
        typer.echo(f"SQLite backup created: {backup_path}")
    uvicorn.run(
        "app.api.main:app",
        host=host or settings.api_host,
        port=port or settings.api_port,
        reload=reload,
    )


@cli.command("ui")
def run_ui(port: int | None = typer.Option(None, help="Streamlit UI port")) -> None:
    """Launch the Streamlit Campaign Wizard & Operations UI."""
    import os
    from pathlib import Path

    settings = get_settings()
    target_port = str(port or settings.ui_port)
    root_dir = str(Path(__file__).resolve().parents[1])
    env = {**os.environ, "PYTHONPATH": root_dir}
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        "app/ui/app.py",
        "--server.port",
        target_port,
    ]
    raise SystemExit(subprocess.call(cmd, env=env))


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
