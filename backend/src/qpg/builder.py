"""Pick questions for a paper from a blueprint.

Rules:
  - only `approved` questions of the right class / subject / type / chapters
  - at most one question per cluster in the whole paper
  - chapters are visited round-robin so every listed chapter is represented
  - within a chapter, questions that appeared in more (and more recent) exams
    are more likely to be picked, but nothing is deterministic beyond the seed
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Question


class Header(BaseModel):
    institute: str = "LIFE EDUCATION CENTRE"
    module: str | int | None = None
    klass: str = Field(alias="class")
    subject: str
    total_marks: float | None = None
    time: str | None = None

    model_config = {"populate_by_name": True}


class SectionSpec(BaseModel):
    code: str
    title: str
    instruction: str | None = None
    type: Literal["mcq", "short", "long"]
    count: int = Field(ge=1)
    chapters: list[int] | None = None  # None = every chapter
    section: str | None = None  # restrict to bank section (defaults to code)
    tags_any: list[str] | None = None  # e.g. ["PE,PM"]; None = no filter
    marks_each: float | None = None  # overrides the bank's marks when shown


class Blueprint(BaseModel):
    header: Header
    language: Literal["en", "ur", "sd", "ar"] = "en"
    target_pages: int = Field(default=2, ge=1, le=6)
    sections: list[SectionSpec]


@dataclass
class BuildResult:
    selection: dict[str, list[str]]
    warnings: list[str] = field(default_factory=list)


def _weight(q: Question, newest_year: int) -> float:
    years = q.years_appeared or []
    recent = sum(1 for y in years if y >= newest_year - 1)
    return 1.0 + len(years) + recent


def _pool(db: Session, bp: Blueprint, spec: SectionSpec) -> list[Question]:
    stmt = select(Question).where(
        Question.status == "approved",
        Question.klass == bp.header.klass,
        Question.subject == bp.header.subject,
        Question.qtype == spec.type,
        Question.section == (spec.section or spec.code),
    )
    if spec.chapters:
        stmt = stmt.where(Question.chapter.in_(spec.chapters))
    rows = list(db.scalars(stmt.order_by(Question.id)).all())
    if spec.tags_any:
        wanted = set(spec.tags_any)
        rows = [r for r in rows if not r.group_tags or wanted & set(r.group_tags)]
    return rows


def _weighted_pick(rng: random.Random, items: list[Question], newest: int) -> Question:
    return rng.choices(items, weights=[_weight(q, newest) for q in items], k=1)[0]


def build(db: Session, bp: Blueprint, seed: int) -> BuildResult:
    rng = random.Random(seed)
    used_clusters: set[str] = set()
    result = BuildResult(selection={})

    for spec in bp.sections:
        pool = _pool(db, bp, spec)
        newest = max((y for q in pool for y in (q.years_appeared or [])), default=0)
        by_chapter: dict[int, list[Question]] = {}
        for q in pool:
            by_chapter.setdefault(q.chapter, []).append(q)
        chapters = sorted(by_chapter)
        rng.shuffle(chapters)

        picked: list[Question] = []
        while len(picked) < spec.count and chapters:
            for ch in list(chapters):
                if len(picked) >= spec.count:
                    break
                options = [q for q in by_chapter[ch] if q.cluster_id not in used_clusters]
                if not options:
                    chapters.remove(ch)
                    continue
                q = _weighted_pick(rng, options, newest)
                picked.append(q)
                used_clusters.add(q.cluster_id)

        if len(picked) < spec.count:
            result.warnings.append(
                f"Section {spec.code}: wanted {spec.count} {spec.type} questions, bank had only {len(picked)} usable"
            )
        # Print in chapter order, which is how teachers expect to read a paper.
        picked.sort(key=lambda q: (q.chapter, q.id))
        result.selection[spec.code] = [q.id for q in picked]
    return result


def swap(db: Session, bp: Blueprint, selection: dict[str, list[str]], question_id: str, seed: int) -> str:
    """Replace one question, preferring the same chapter. Returns the new id."""
    code = next((c for c, ids in selection.items() if question_id in ids), None)
    if code is None:
        raise KeyError(f"{question_id} is not in this paper")
    spec = next(s for s in bp.sections if s.code == code)
    old = db.get(Question, question_id)
    assert old is not None

    in_paper = [db.get(Question, i) for ids in selection.values() for i in ids]
    used_clusters = {q.cluster_id for q in in_paper if q is not None}
    pool = [q for q in _pool(db, bp, spec) if q.cluster_id not in used_clusters]
    if not pool:
        raise LookupError(f"no unused question left for section {code}")
    same_chapter = [q for q in pool if q.chapter == old.chapter]
    newest = max((y for q in pool for y in (q.years_appeared or [])), default=0)
    new = _weighted_pick(random.Random(seed), same_chapter or pool, newest)

    selection[code] = [new.id if i == question_id else i for i in selection[code]]
    return new.id
