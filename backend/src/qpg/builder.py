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
import re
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
    code: str  # the section's id inside the paper; its printed letter comes from its position
    name: str | None = None  # e.g. "Short Questions": printed as "SECTION 'B' (Short Questions)"
    title: str | None = None  # the whole printed title, when it should not be made from `name`
    instruction: str | None = None  # the whole printed instruction; None = written from the counts
    lead: str | None = None  # a line put before the automatic instruction, e.g. "Do as directed."
    type: Literal["mcq", "short", "long"]
    count: int = Field(ge=1)  # numbered questions printed
    attempt: int | None = Field(default=None, ge=1)  # how many students answer; None = all
    marks_each: float | None = None  # marks per numbered question; None = the type's default
    compulsory: list[str] = Field(default_factory=list)  # question ids printed "(Compulsory)"
    parts: int = Field(default=1, ge=1, le=6)  # bank questions printed as one numbered question: (a), (b)...
    source: Literal["chapters", "general", "all"] = "chapters"  # paper's chapters, chapter 0 only, or every chapter
    chapters: list[int] | None = None  # explicit chapters; overrides `source`
    section: str | None = None  # bank section; defaults to the type's (mcq A, short B, long C)
    tags_any: list[str] | None = None  # e.g. ["PE,PM"]; None = no filter
    # "question": no fill-in-the-blank items (e.g. a science short-question section);
    # "blank": fill-in-the-blank items only (an objective section); "any": both.
    form: Literal["question", "blank", "any"] = "any"
    max_chars: int | None = None  # leave out longer questions (e.g. whole cloze passages in a grammar section)

    @property
    def needed(self) -> int:
        """Bank questions this section holds."""
        return self.count * self.parts

    @property
    def objective(self) -> bool:
        return self.type == "mcq" or self.form == "blank"


BANK_SECTION = {"mcq": "A", "short": "B", "long": "C"}
DEFAULT_MARKS = {"mcq": 1, "short": 4, "long": 8}


def marks_each(spec: SectionSpec) -> float:
    return spec.marks_each if spec.marks_each is not None else DEFAULT_MARKS[spec.type]


def answered(spec: SectionSpec) -> int:
    return min(spec.attempt or spec.count, spec.count)


def section_marks(spec: SectionSpec) -> float:
    return answered(spec) * marks_each(spec)


class Blueprint(BaseModel):
    header: Header
    language: Literal["en", "ur", "sd", "ar"] = "en"
    target_pages: int = Field(default=2, ge=1, le=6)
    chapters: list[int] | None = None  # the paper's chapters (sections with source "chapters"); None = all
    sections: list[SectionSpec]

    def total_marks(self) -> float:
        """The header's total, or the sum of what students answer in each section."""
        if self.header.total_marks is not None:
            return self.header.total_marks
        return sum(section_marks(s) for s in self.sections)


def section_chapters(bp: Blueprint, spec: SectionSpec) -> list[int] | None:
    if spec.chapters:
        return spec.chapters
    if spec.source == "general":
        return [0]
    if spec.source == "all" or not bp.chapters:
        return None
    return [c for c in bp.chapters if c != 0] or None


@dataclass
class BuildResult:
    selection: dict[str, list[str]]
    warnings: list[str] = field(default_factory=list)


def _weight(q: Question, newest_year: int) -> float:
    years = q.years_appeared or []
    recent = sum(1 for y in years if y >= newest_year - 1)
    return 1.0 + len(years) + recent


_BLANK = re.compile(r"_{3,}|\.{5,}|…{2,}")


def _length(q: Question) -> int:
    parts = sum(len(p.get("text", "")) for p in (q.parts or []))
    return len(q.stem or "") + sum(len(o) for o in (q.options or [])) + parts


def is_blank(q: Question) -> bool:
    """A fill-in-the-blank item: the stem has a gap to write in."""
    return bool(_BLANK.search(q.stem or ""))


def _pool(db: Session, bp: Blueprint, spec: SectionSpec) -> list[Question]:
    stmt = select(Question).where(
        Question.status == "approved",
        Question.klass == bp.header.klass,
        Question.subject == bp.header.subject,
        Question.language == bp.language,
        Question.qtype == spec.type,
        Question.section == (spec.section or BANK_SECTION[spec.type]),
    )
    chapters = section_chapters(bp, spec)
    if chapters:
        stmt = stmt.where(Question.chapter.in_(chapters))
    rows = list(db.scalars(stmt.order_by(Question.id)).all())
    if spec.tags_any:
        wanted = set(spec.tags_any)
        rows = [r for r in rows if not r.group_tags or wanted & set(r.group_tags)]
    if spec.max_chars:
        rows = [r for r in rows if _length(r) <= spec.max_chars]
    if spec.type != "mcq" and spec.form != "any":
        rows = [r for r in rows if is_blank(r) == (spec.form == "blank")]
    return rows


def _weighted_pick(rng: random.Random, items: list[Question], newest: int) -> Question:
    return rng.choices(items, weights=[_weight(q, newest) for q in items], k=1)[0]


def _pick(db: Session, bp: Blueprint, spec: SectionSpec, rng: random.Random, used_clusters: set[str],
          n: int) -> list[Question]:
    """Up to `n` questions for one section, visiting its chapters round-robin and
    skipping clusters already used anywhere in the paper (which it updates)."""
    pool = _pool(db, bp, spec)
    newest = max((y for q in pool for y in (q.years_appeared or [])), default=0)
    by_chapter: dict[int, list[Question]] = {}
    for q in pool:
        by_chapter.setdefault(q.chapter, []).append(q)
    chapters = sorted(by_chapter)
    rng.shuffle(chapters)

    picked: list[Question] = []
    while len(picked) < n and chapters:
        for ch in list(chapters):
            if len(picked) >= n:
                break
            options = [q for q in by_chapter[ch] if q.cluster_id not in used_clusters]
            if not options:
                chapters.remove(ch)
                continue
            q = _weighted_pick(rng, options, newest)
            picked.append(q)
            used_clusters.add(q.cluster_id)
    return picked


def _short_warning(spec: SectionSpec, got: int) -> str:
    return f"Section {spec.code}: wanted {spec.needed} {spec.type} questions, bank had only {got} usable"


def build(db: Session, bp: Blueprint, seed: int) -> BuildResult:
    rng = random.Random(seed)
    used_clusters: set[str] = set()
    result = BuildResult(selection={})
    for spec in bp.sections:
        picked = _pick(db, bp, spec, rng, used_clusters, spec.needed)
        if len(picked) < spec.needed:
            result.warnings.append(_short_warning(spec, len(picked)))
        # Print in chapter order, which is how teachers expect to read a paper.
        picked.sort(key=lambda q: (q.chapter, q.id))
        result.selection[spec.code] = [q.id for q in picked]
    return result


def fit_selection(db: Session, bp: Blueprint, selection: dict[str, list[str]], seed: int) -> BuildResult:
    """Make `selection` match the blueprint's sections, keeping every question already
    chosen where it still fits: a section that grew is topped up (no cluster twice in the
    paper), one that shrank loses questions from the end, a new section is filled, and a
    section whose question type changed is picked afresh."""
    rng = random.Random(seed)
    result = BuildResult(selection={})
    kept: dict[str, list[Question]] = {}
    for spec in bp.sections:
        qs = [q for i in selection.get(spec.code, []) if (q := db.get(Question, i)) is not None and q.qtype == spec.type]
        kept[spec.code] = qs[: spec.needed]
    used_clusters = {q.cluster_id for qs in kept.values() for q in qs}
    for spec in bp.sections:
        ids = [q.id for q in kept[spec.code]]
        if len(ids) < spec.needed:
            ids += [q.id for q in _pick(db, bp, spec, rng, used_clusters, spec.needed - len(ids))]
            if len(ids) < spec.needed:
                result.warnings.append(_short_warning(spec, len(ids)))
        result.selection[spec.code] = ids
    return result


def section_of(selection: dict[str, list[str]], question_id: str) -> str:
    code = next((c for c, ids in selection.items() if question_id in ids), None)
    if code is None:
        raise KeyError(f"{question_id} is not in this paper")
    return code


def candidates(db: Session, bp: Blueprint, selection: dict[str, list[str]], question_id: str) -> list[Question]:
    """Questions that may replace `question_id`: its section's pool minus every
    cluster already in the paper. Same chapter first, then most-asked first."""
    code = section_of(selection, question_id)
    spec = next(s for s in bp.sections if s.code == code)
    old = db.get(Question, question_id)
    assert old is not None
    in_paper = [db.get(Question, i) for ids in selection.values() for i in ids]
    used_clusters = {q.cluster_id for q in in_paper if q is not None}
    pool = [q for q in _pool(db, bp, spec) if q.cluster_id not in used_clusters]
    newest = max((y for q in pool for y in (q.years_appeared or [])), default=0)
    pool.sort(key=lambda q: (q.chapter != old.chapter, -_weight(q, newest), q.id))
    return pool


def swap(db: Session, bp: Blueprint, selection: dict[str, list[str]], question_id: str, seed: int,
         replacement_id: str | None = None) -> str:
    """Replace one question with `replacement_id`, or with a weighted random pick
    from the same chapter (any listed chapter if that one is used up). Returns the new id."""
    code = section_of(selection, question_id)
    pool = candidates(db, bp, selection, question_id)
    if replacement_id is not None:
        new = next((q for q in pool if q.id == replacement_id), None)
        if new is None:
            raise LookupError(f"{replacement_id} cannot replace {question_id} in this paper")
    else:
        if not pool:
            raise LookupError(f"no unused question left for section {code}")
        old_chapter = db.get(Question, question_id).chapter  # type: ignore[union-attr]
        same_chapter = [q for q in pool if q.chapter == old_chapter]
        newest = max((y for q in pool for y in (q.years_appeared or [])), default=0)
        new = _weighted_pick(random.Random(seed), same_chapter or pool, newest)

    selection[code] = [new.id if i == question_id else i for i in selection[code]]
    return new.id
