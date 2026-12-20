"""New-book cutoff policy (config/subject_editions.yaml)."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from . import settings


@dataclass(frozen=True)
class EditionPolicy:
    default_cutoff: int
    subjects: dict[str, dict[str, dict]]

    def cutoff(self, klass: str, subject: str) -> int:
        entry = self.subjects.get(klass, {}).get(subject) or {}
        return int(entry.get("cutoff", self.default_cutoff))

    def is_new_book(
        self,
        klass: str,
        subject: str,
        years_appeared: list[int],
        book_edition_year: int | None = None,
        verified_new_syllabus: bool = False,
    ) -> bool:
        if verified_new_syllabus:
            return True
        cut = self.cutoff(klass, subject)
        if book_edition_year is not None and book_edition_year >= cut:
            return True
        return any(y >= cut for y in years_appeared)


def load(path: Path | None = None) -> EditionPolicy:
    data = yaml.safe_load(Path(path or settings.EDITIONS_FILE).read_text(encoding="utf-8")) or {}
    return EditionPolicy(int(data.get("default_cutoff", 2023)), data.get("subjects") or {})


@lru_cache(maxsize=1)
def default_policy() -> EditionPolicy:
    return load()
