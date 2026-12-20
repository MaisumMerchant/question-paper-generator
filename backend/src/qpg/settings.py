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

EDITIONS_FILE = Path(os.environ.get("QPG_EDITIONS_FILE", CONFIG_DIR / "subject_editions.yaml"))

# Windows has no Pango; WeasyPrint loads it from MSYS2 (see README).
GTK_BIN = os.environ.get("QPG_GTK_BIN", r"C:\msys64\ucrt64\bin")


def ensure_gtk_on_windows() -> None:
    """Make Pango/GObject DLLs findable before WeasyPrint is imported."""
    if os.name != "nt" or not Path(GTK_BIN).is_dir():
        return
    os.environ.setdefault("WEASYPRINT_DLL_DIRECTORIES", GTK_BIN)
