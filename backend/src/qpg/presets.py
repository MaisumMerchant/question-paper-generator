"""Default paper layouts per subject.

A layout is {"header": {time, total_marks?}, "target_pages"?, "sections": [section fields]}.
Layouts saved from the dashboard ("Save as default") live in the database and win
over config/paper_presets.yaml. The first key that exists is used:

    "XI PST (Urdu)", "XI PST", "PST (Urdu)", "PST", "default"
"""

from __future__ import annotations

import yaml
from sqlalchemy.orm import Session

from . import settings
from .models import Preset

LANGUAGE_NAMES = {"en": "English", "ur": "Urdu", "sd": "Sindhi", "ar": "Arabic"}
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def from_file() -> dict:
    return yaml.safe_load(settings.PRESETS_FILE.read_text(encoding="utf-8")) or {}


def keys(klass: str, subject: str, language: str) -> list[str]:
    lang = LANGUAGE_NAMES.get(language, language)
    return [f"{klass} {subject} ({lang})", f"{klass} {subject}", f"{subject} ({lang})", subject, "default"]


def lookup(db: Session, klass: str, subject: str, language: str) -> dict:
    file = from_file()
    for key in keys(klass, subject, language):
        saved = db.get(Preset, key)
        if saved is not None:
            return saved.layout
        if key in file:
            return file[key]
    raise LookupError("no default layout: config/paper_presets.yaml needs a 'default' entry")


def save(db: Session, klass: str, subject: str, language: str, layout: dict) -> str:
    key = keys(klass, subject, language)[0]
    row = db.get(Preset, key)
    if row is None:
        db.add(Preset(key=key, layout=layout))
    else:
        row.layout = layout
    db.commit()
    return key


def sections_of(layout: dict) -> list[dict]:
    """The layout's sections with an id each (A, B, C...) for a new paper."""
    return [{**s, "code": LETTERS[i]} for i, s in enumerate(layout.get("sections", []))]
