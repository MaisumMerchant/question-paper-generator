"""Runtime settings, read from environment variables."""

from __future__ import annotations

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
CONFIG_DIR = BACKEND_DIR / "config"

# SQLite for local work; point at Supabase/Postgres in production, e.g.
# postgresql+psycopg://user:pass@host:5432/postgres
DATABASE_URL = os.environ.get("QPG_DATABASE_URL", f"sqlite:///{(BACKEND_DIR / 'qpg.db').as_posix()}")

# Where rendered review/print PDFs are written.
STORAGE_DIR = Path(os.environ.get("QPG_STORAGE_DIR", BACKEND_DIR / "storage"))

# Approved papers' final PDFs are copied here in IX/ X/ XI/ XII/ folders. Point it
# at a Google Drive for Desktop folder to archive straight into Drive.
def archive_dir() -> Path:
    return Path(os.environ.get("QPG_ARCHIVE_DIR", STORAGE_DIR / "approved"))

# The address teachers open; review links are built on it.
PUBLIC_URL = os.environ.get("QPG_PUBLIC_URL", "http://127.0.0.1:8000").rstrip("/")


def _secret(env: str, name: str) -> str:
    """From the environment, else generated once and kept in the storage dir."""
    if os.environ.get(env):
        return os.environ[env]
    import secrets

    path = STORAGE_DIR / name
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_urlsafe(32), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def link_secret() -> str:
    """Signs teacher review links."""
    return _secret("QPG_SECRET", "link-secret.txt")


def admin_key() -> str:
    """Unlocks the admin dashboard and admin API."""
    return _secret("QPG_ADMIN_KEY", "admin-key.txt")


PRESETS_FILE = Path(os.environ.get("QPG_PRESETS_FILE", CONFIG_DIR / "paper_presets.yaml"))
EDITIONS_FILE = Path(os.environ.get("QPG_EDITIONS_FILE", CONFIG_DIR / "subject_editions.yaml"))

# Windows has no Pango; WeasyPrint loads it from MSYS2 (see README).
GTK_BIN = os.environ.get("QPG_GTK_BIN", r"C:\msys64\ucrt64\bin")


def ensure_gtk_on_windows() -> None:
    """Make Pango/GObject DLLs findable before WeasyPrint is imported."""
    if os.name != "nt" or not Path(GTK_BIN).is_dir():
        return
    os.environ.setdefault("WEASYPRINT_DLL_DIRECTORIES", GTK_BIN)
