"""Paper lifecycle: build -> render -> versioned PDFs; swap, edit, approve.

Every change made through a paper re-renders both PDFs as a new version and
records who made it, so nothing is ever overwritten.
"""

from __future__ import annotations

import random
import re
import shutil
from pathlib import Path

from sqlalchemy.orm import Session

from . import settings
from .builder import Blueprint, build, section_of, swap
from .ingest import Importer, ImportReport
from .models import Paper, PaperVersion, Question, QuestionEdit

IMAGE_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024


class Locked(Exception):
    """The paper is approved; it can no longer change."""


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")


def _questions(db: Session, selection: dict[str, list[str]]) -> dict[str, Question]:
    ids = [i for ids in selection.values() for i in ids]
    found = {q.id: q for q in (db.get(Question, i) for i in ids) if q is not None}
    missing = set(ids) - set(found)
    if missing:
        raise LookupError(f"questions not found: {sorted(missing)}")
    return found


def _stem(paper: Paper) -> str:
    h = Blueprint.model_validate(paper.blueprint).header
    stem = f"{h.klass}-{_slug(h.subject)}"
    if h.module is not None:
        stem += f"-module{h.module}"
    return stem


def _render_version(db: Session, paper: Paper, selection: dict[str, list[str]], note: str) -> PaperVersion:
    from .render.engine import render  # imported lazily: needs Pango

    bp = Blueprint.model_validate(paper.blueprint)
    result = render(bp, selection, _questions(db, selection))
    number = len(paper.versions) + 1

    folder = settings.STORAGE_DIR / "papers" / bp.header.klass
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{_stem(paper)}-{paper.id}-v{number}"
    review = folder / f"{stem}-review.pdf"
    printed = folder / f"{stem}-print-2up.pdf"
    review.write_bytes(result.review_pdf)
    printed.write_bytes(result.print_pdf)

    version = PaperVersion(
        paper_id=paper.id,
        number=number,
        selection=selection,
        note=note[:300],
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


def _unlocked(paper: Paper) -> None:
    if paper.status == "approved":
        raise Locked("paper is approved and locked")


def _selection(paper: Paper) -> dict[str, list[str]]:
    latest = paper.latest
    assert latest is not None
    return {k: list(v) for k, v in latest.selection.items()}


def _in_paper(paper: Paper, question_id: str) -> None:
    section_of(_selection(paper), question_id)  # raises KeyError


def create(db: Session, blueprint: dict | Blueprint, seed: int | None = None) -> tuple[Paper, list[str]]:
    bp = blueprint if isinstance(blueprint, Blueprint) else Blueprint.model_validate(blueprint)
    seed = seed if seed is not None else random.randrange(1, 2**31)
    built = build(db, bp, seed)
    paper = Paper(blueprint=bp.model_dump(by_alias=True), seed=seed)
    db.add(paper)
    db.flush()
    version = _render_version(db, paper, built.selection, note="generated")
    return paper, built.warnings + layout_notes(version, bp.target_pages)


MIN_LAST_PAGE_FILL = 0.65  # the blueprint's "balanced bottom fill" on the last page


def layout_notes(version: PaperVersion, target_pages: int) -> list[str]:
    """What the admin should know about how the paper came out on paper."""
    from .render.engine import MAX_PT

    if version.overflow:
        return [f"Too long for {target_pages} page(s) even at the smallest font: it takes {version.pages}. "
                "Remove a question or two, or allow another page."]
    if version.pages < target_pages:
        return [f"The paper fits on {version.pages} page(s), not {target_pages}: add questions, or set Pages to "
                f"{version.pages}."]
    if version.pages == target_pages and version.font_pt >= MAX_PT and version.last_page_fill < MIN_LAST_PAGE_FILL:
        return [f"The last page is only {version.last_page_fill:.0%} full at the largest font: "
                "add a question or two so the paper fills its pages."]
    return []


def swap_question(db: Session, paper: Paper, question_id: str, replacement_id: str | None = None,
                  by: str = "admin") -> PaperVersion:
    _unlocked(paper)
    bp = Blueprint.model_validate(paper.blueprint)
    selection = _selection(paper)
    new_id = swap(db, bp, selection, question_id, seed=paper.seed + len(paper.versions),
                  replacement_id=replacement_id)
    return _render_version(db, paper, selection, note=f"{by}: swap {question_id} -> {new_id}")


def edit_question(db: Session, question: Question, by: str, stem: str | None = None,
                  options: list[str] | None = None, status: str | None = None) -> bool:
    """Fix a question in the bank, logged. Hashes stay as they were, so a re-import
    of the original text still merges into this row instead of bringing the typo back."""
    before = {"stem": question.stem, "options": question.options, "status": question.status}
    if stem is not None:
        question.stem = stem.strip()
    if options is not None:
        if question.qtype == "mcq" and len([o for o in options if o.strip()]) < 2:
            raise ValueError("an mcq needs at least two options")
        question.options = [o.strip() for o in options if o.strip()] or None
    if status is not None:
        question.status = status
    after = {"stem": question.stem, "options": question.options, "status": question.status}
    if after == before:
        return False
    db.add(QuestionEdit(question_id=question.id, by=by, before=before, after=after))
    db.commit()
    return True


def edit_in_paper(db: Session, paper: Paper, question_id: str, by: str, stem: str | None = None,
                  options: list[str] | None = None) -> PaperVersion | None:
    _unlocked(paper)
    _in_paper(paper, question_id)
    q = db.get(Question, question_id)
    assert q is not None
    if not edit_question(db, q, by, stem=stem, options=options):
        return None
    return _render_version(db, paper, _selection(paper), note=f"{by}: edit {question_id}")


def save_image(db: Session, question: Question, data: bytes, content_type: str, by: str) -> None:
    """Attach a figure to a question; the renderer prints it under the stem."""
    ext = IMAGE_TYPES.get(content_type)
    if ext is None:
        raise ValueError("upload a JPEG, PNG or WebP image")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image is larger than 8 MB")
    folder = settings.STORAGE_DIR / "images"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{question.id}-{len(list(folder.glob(question.id + '-*'))) + 1}{ext}"
    (folder / name).write_bytes(data)
    before = {"image": question.image}
    question.image = f"images/{name}"  # relative to STORAGE_DIR, the renderer's base URL
    db.add(QuestionEdit(question_id=question.id, by=by, before=before, after={"image": question.image}))
    db.commit()


def image_in_paper(db: Session, paper: Paper, question_id: str, data: bytes, content_type: str,
                   by: str) -> PaperVersion:
    _unlocked(paper)
    _in_paper(paper, question_id)
    q = db.get(Question, question_id)
    assert q is not None
    save_image(db, q, data, content_type, by)
    return _render_version(db, paper, _selection(paper), note=f"{by}: figure for {question_id}")


def replace_with_own(db: Session, paper: Paper, question_id: str, by: str, stem: str,
                     options: list[str] | None = None) -> PaperVersion:
    """Put a teacher's own question in place of `question_id`. It joins the bank
    (same class, subject, chapter and section), deduplicated like any import."""
    _unlocked(paper)
    selection = _selection(paper)
    code = section_of(selection, question_id)
    old = db.get(Question, question_id)
    assert old is not None
    options = [o.strip() for o in options or [] if o.strip()] or None
    if old.qtype == "mcq" and len(options or []) < 2:
        raise ValueError("an mcq needs at least two options")
    if old.qtype != "mcq":
        options = None
    importer = Importer(db)
    report = ImportReport()
    importer.add({
        "class": old.klass, "subject": old.subject, "chapter": old.chapter,
        "chapter_title": old.chapter_title, "section": old.section, "type": old.qtype,
        "marks": old.marks, "language": old.language, "stem": stem.strip(), "options": options,
        "source": f"teacher: {by}", "verified_new_syllabus": True,
    }, report)
    db.commit()
    detail = report.details[-1]
    new_id = detail.get("id") or detail["into"]
    new = db.get(Question, new_id)
    others = {db.get(Question, i).cluster_id for ids in selection.values() for i in ids if i != question_id}
    if new.cluster_id in others:  # type: ignore[union-attr]
        raise LookupError("this question duplicates one already in the paper")
    selection[code] = [new_id if i == question_id else i for i in selection[code]]
    return _render_version(db, paper, selection, note=f"{by}: own question {new_id} for {question_id}")


def rerender(db: Session, paper: Paper, note: str = "re-render") -> PaperVersion:
    _unlocked(paper)
    return _render_version(db, paper, _selection(paper), note=note)


def approve(db: Session, paper: Paper, by: str = "admin") -> Paper:
    """Lock the paper and copy its final PDFs into the archive's class folder."""
    _unlocked(paper)
    v = paper.latest
    assert v is not None
    folder = settings.archive_dir() / Blueprint.model_validate(paper.blueprint).header.klass
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{_stem(paper)}-{paper.id}"
    shutil.copyfile(v.review_pdf, folder / f"{name}-review.pdf")  # type: ignore[arg-type]
    shutil.copyfile(v.print_pdf, folder / f"{name}-print-2up.pdf")  # type: ignore[arg-type]
    paper.status = "approved"
    v.note = f"{v.note}; approved by {by}"[:300]
    db.commit()
    return paper


def page_image(version: PaperVersion, page: int) -> Path:
    """PNG of one review page, rendered once and cached next to the PDF."""
    pdf = Path(version.review_pdf)  # type: ignore[arg-type]
    png = pdf.with_name(f"{pdf.stem}-p{page}.png")
    if not png.is_file():
        import pypdfium2

        doc = pypdfium2.PdfDocument(str(pdf))
        try:
            if not 1 <= page <= len(doc):
                raise IndexError(page)
            doc[page - 1].render(scale=1.5).to_pil().save(png)
        finally:
            doc.close()
    return png
