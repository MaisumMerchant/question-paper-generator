"""Paper lifecycle: build -> render -> versioned PDFs; swap and re-render."""

from __future__ import annotations

import random
import re

from sqlalchemy.orm import Session

from . import settings
from .builder import Blueprint, build, swap
from .models import Paper, PaperVersion, Question


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")


def _questions(db: Session, selection: dict[str, list[str]]) -> dict[str, Question]:
    ids = [i for ids in selection.values() for i in ids]
    found = {q.id: q for q in (db.get(Question, i) for i in ids) if q is not None}
    missing = set(ids) - set(found)
    if missing:
        raise LookupError(f"questions not found: {sorted(missing)}")
    return found


def _render_version(db: Session, paper: Paper, selection: dict[str, list[str]], note: str) -> PaperVersion:
    from .render.engine import render  # imported lazily: needs Pango

    bp = Blueprint.model_validate(paper.blueprint)
    result = render(bp, selection, _questions(db, selection))
    number = len(paper.versions) + 1

    h = bp.header
    folder = settings.STORAGE_DIR / "papers" / h.klass
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{h.klass}-{_slug(h.subject)}"
    if h.module is not None:
        stem += f"-module{h.module}"
    stem += f"-{paper.id}-v{number}"
    review = folder / f"{stem}-review.pdf"
    printed = folder / f"{stem}-print-2up.pdf"
    review.write_bytes(result.review_pdf)
    printed.write_bytes(result.print_pdf)

    version = PaperVersion(
        paper_id=paper.id,
        number=number,
        selection=selection,
        note=note,
        font_pt=result.font_pt,
        pages=result.pages,
        last_page_fill=result.last_page_fill,
        overflow=result.overflow,
        review_pdf=str(review),
        print_pdf=str(printed),
    )
    paper.versions.append(version)
    db.commit()
    return version


def create(db: Session, blueprint: dict | Blueprint, seed: int | None = None) -> tuple[Paper, list[str]]:
    bp = blueprint if isinstance(blueprint, Blueprint) else Blueprint.model_validate(blueprint)
    seed = seed if seed is not None else random.randrange(1, 2**31)
    built = build(db, bp, seed)
    paper = Paper(blueprint=bp.model_dump(by_alias=True), seed=seed)
    db.add(paper)
    db.flush()
    _render_version(db, paper, built.selection, note="generated")
    return paper, built.warnings


def swap_question(db: Session, paper: Paper, question_id: str) -> PaperVersion:
    if paper.status == "approved":
        raise PermissionError("paper is approved and locked")
    latest = paper.latest
    assert latest is not None
    bp = Blueprint.model_validate(paper.blueprint)
    selection = {k: list(v) for k, v in latest.selection.items()}
    new_id = swap(db, bp, selection, question_id, seed=paper.seed + len(paper.versions))
    return _render_version(db, paper, selection, note=f"swap {question_id} -> {new_id}")


def rerender(db: Session, paper: Paper, note: str = "re-render") -> PaperVersion:
    latest = paper.latest
    assert latest is not None
    return _render_version(db, paper, dict(latest.selection), note=note)


def approve(db: Session, paper: Paper) -> Paper:
    paper.status = "approved"
    db.commit()
    return paper
