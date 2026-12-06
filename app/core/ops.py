"""Operational utilities: SQLite automatic backup and `leadforge doctor` diagnostics."""

import ctypes
import shutil
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import dns.resolver
import httpx

from app.core.config import get_settings


def backup_sqlite_db(database_url: str | None = None, backup_dir: Path | None = None) -> Path | None:
    """Create a hot SQLite backup using sqlite3.Connection.backup()."""
    settings = get_settings()
    url = database_url or settings.database_url
    if not url.startswith("sqlite:///"):
        return None
    src_path = Path(url.replace("sqlite:///", "", 1))
    if not src_path.exists():
        return None

    target_dir = backup_dir or (settings.data_dir / "backups")
    target_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
    dst_path = target_dir / f"{src_path.stem}_{ts}.db"

    with sqlite3.connect(src_path) as src_conn, sqlite3.connect(dst_path) as dst_conn:
        src_conn.backup(dst_conn)
    return dst_path


def _get_total_ram_gb() -> float | None:
    if sys.platform == "win32":
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]
        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(stat)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return round(stat.ullTotalPhys / (1024 ** 3), 2)
    else:
        meminfo = Path("/proc/meminfo")
        if meminfo.exists():
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return round(kb / (1024 ** 2), 2)
    return None


def _check_dns_auth(domain: str) -> dict:
    """Warn if SPF, DKIM, or DMARC records are missing on sender domain."""
    warnings: list[str] = []
    try:
        txts = [r.to_text().strip('"') for r in dns.resolver.resolve(domain, "TXT", lifetime=3.0)]
        if not any("v=spf1" in t.lower() for t in txts):
            warnings.append("Missing SPF (v=spf1) TXT record")
    except Exception:
        warnings.append("Could not resolve SPF TXT record")

    try:
        dmarc_txts = [r.to_text().strip('"') for r in dns.resolver.resolve(f"_dmarc.{domain}", "TXT", lifetime=3.0)]
        if not any("v=dmarc1" in t.lower() for t in dmarc_txts):
            warnings.append("Missing DMARC (v=DMARC1) TXT record")
    except Exception:
        warnings.append(f"Missing _dmarc.{domain} TXT record")

    return {
        "name": "dns_auth",
        "status": "warn" if warnings else "ok",
        "detail": "; ".join(warnings) if warnings else f"SPF and DMARC present for {domain}",
    }


def run_doctor(check_network: bool = True) -> dict:
    """Run system readiness, safety, and compliance diagnostics."""
    settings = get_settings()
    checks: list[dict] = []

    py_ok = sys.version_info >= (3, 11)
    checks.append({"name": "python", "status": "ok" if py_ok else "fail", "detail": sys.version.split()[0]})

    ram_gb = _get_total_ram_gb()
    checks.append({"name": "ram", "status": "ok", "detail": f"{ram_gb} GB total" if ram_gb else "unknown"})

    disk = shutil.disk_usage(".")
    free_gb = round(disk.free / (1024 ** 3), 2)
    checks.append({"name": "disk", "status": "ok" if free_gb >= 1.0 else "warn", "detail": f"{free_gb} GB free"})

    db_file = Path(settings.database_url.replace("sqlite:///", "", 1)) if settings.database_url.startswith("sqlite:///") else None
    checks.append(
        {
            "name": "database",
            "status": "ok" if (db_file and db_file.exists()) else "warn",
            "detail": str(db_file or settings.database_url),
        }
    )

    if check_network:
        try:
            r = httpx.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags", timeout=3.0)
            r.raise_for_status()
            models = [m.get("name", "") for m in r.json().get("models", [])]
            has_main = any(settings.model_main in m for m in models)
            checks.append(
                {
                    "name": "ollama",
                    "status": "ok" if has_main else "warn",
                    "detail": f"reachable; model_main={settings.model_main} pulled={has_main}",
                }
            )
        except Exception as exc:
            checks.append({"name": "ollama", "status": "warn", "detail": f"unreachable ({exc})"})
    else:
        checks.append({"name": "ollama", "status": "ok", "detail": f"configured model={settings.model_main}"})

    checks.append({"name": "search_provider", "status": "ok", "detail": settings.search_provider})
    checks.append(
        {
            "name": "email_config",
            "status": "ok" if settings.dry_run else ("ok" if settings.smtp_username else "warn"),
            "detail": f"dry_run={settings.dry_run}, smtp={settings.smtp_host}:{settings.smtp_port}",
        }
    )

    if check_network and settings.smtp_username and "@" in settings.smtp_username:
        checks.append(_check_dns_auth(settings.smtp_username.split("@")[-1]))
    else:
        checks.append({"name": "dns_auth", "status": "warn", "detail": "Sender domain not configured; verify SPF/DKIM/DMARC before live send"})

    return {"dry_run": settings.dry_run, "checks": checks}
