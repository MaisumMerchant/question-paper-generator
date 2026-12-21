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
from . import presets
from .builder import Blueprint, SectionSpec, build, fit_selection, marks_each, section_of, swap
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
        blueprint=paper.blueprint,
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


# ---------- the paper's layout: sections, counts, marks ----------

def new_paper(db: Session, klass: str, subject: str, language: str, chapters: list[int] | None = None,
              module: str | int | None = None, seed: int | None = None) -> tuple[Paper, list[str]]:
    """A paper laid out from the subject's default layout."""
    layout = presets.lookup(db, klass, subject, language)
    bp = {
        "header": {**layout.get("header", {}), "class": klass, "subject": subject, "module": module},
        "language": language,
        "target_pages": layout.get("target_pages", 2),
        "chapters": chapters or None,
        "sections": presets.sections_of(layout),
    }
    return create(db, bp, seed)


def _letter(bp: Blueprint, code: str) -> str:
    i = next(i for i, s in enumerate(bp.sections) if s.code == code)
    return presets.LETTERS[i]


def _describe(old: Blueprint, new: Blueprint) -> str:
    """A short note of what changed, for the version history."""
    out = []
    before = {s.code: s for s in old.sections}
    for i, s in enumerate(new.sections):
        o = before.pop(s.code, None)
        what = (f"{s.count} {s.type}" + (f", any {s.attempt}" if s.attempt and s.attempt < s.count else "")
                + f", {marks_each(s):g} marks each" + (f", {s.parts} parts" if s.parts > 1 else ""))
        if o is None:
            out.append(f"added section {presets.LETTERS[i]} ({what})")
        elif o.model_dump(exclude={"compulsory"}) != s.model_dump(exclude={"compulsory"}):
            out.append(f"section {presets.LETTERS[i]}: {what}")
    out += [f"removed section {o.name or o.title or o.code}" for o in before.values()]
    if old.header != new.header or old.target_pages != new.target_pages or old.chapters != new.chapters:
        out.append("header or pages changed")
    return "; ".join(out) or "layout saved"


def _relayout(db: Session, paper: Paper, new: Blueprint, selection: dict[str, list[str]], by: str,
              note: str) -> tuple[PaperVersion, list[str]]:
    built = fit_selection(db, new, selection, seed=paper.seed + len(paper.versions))
    in_paper = {i for ids in built.selection.values() for i in ids}
    for spec in new.sections:
        spec.compulsory = [i for i in spec.compulsory if i in in_paper]
    paper.blueprint = new.model_dump(by_alias=True)
    version = _render_version(db, paper, built.selection, note=f"{by}: {note}")
    return version, built.warnings + layout_notes(version, new.target_pages)


def change_layout(db: Session, paper: Paper, layout: dict, by: str) -> tuple[PaperVersion, list[str]]:
    """Apply a new layout (header, target_pages, chapters, sections), keeping the
    questions already chosen wherever they still fit. Class, subject and language stay."""
    _unlocked(paper)
    old = Blueprint.model_validate(paper.blueprint)
    data = old.model_dump(by_alias=True)
    header = {**data["header"], **layout.get("header", {})}
    header.update({"class": old.header.klass, "subject": old.header.subject})
    data.update({k: layout[k] for k in ("target_pages", "chapters", "sections") if k in layout}, header=header)
    taken: set[str] = set()
    for i, sec in enumerate(data["sections"]):  # a new section gets the first free id
        if not sec.get("code") or sec["code"] in taken:
            sec["code"] = next(c for c in presets.LETTERS + "abcdefghijklmnopqrstuvwxyz"
                               if c not in taken and c not in {s.get("code") for s in data["sections"]})
        taken.add(sec["code"])
    if not data["sections"]:
        raise ValueError("a paper needs at least one section")
    new = Blueprint.model_validate(data)
    return _relayout(db, paper, new, _selection(paper), by, _describe(old, new))


def _group(spec: SectionSpec, ids: list[str], question_id: str) -> tuple[int, int]:
    """Start and end of the numbered question (its parts) that holds `question_id`."""
    start = ids.index(question_id) // spec.parts * spec.parts
    return start, min(start + spec.parts, len(ids))


def _spec_of(bp: Blueprint, code: str) -> SectionSpec:
    return next(s for s in bp.sections if s.code == code)


def remove_question(db: Session, paper: Paper, question_id: str, by: str) -> tuple[PaperVersion, list[str]]:
    """Take a numbered question out; its section prints one question fewer."""
    _unlocked(paper)
    bp, selection = Blueprint.model_validate(paper.blueprint), _selection(paper)
    code = section_of(selection, question_id)
    spec = _spec_of(bp, code)
    if spec.count <= 1:
        raise ValueError("this is the section's only question: remove the section instead")
    start, end = _group(spec, selection[code], question_id)
    del selection[code][start:end]
    spec.count -= 1
    if spec.attempt and spec.attempt > spec.count:
        spec.attempt = spec.count
    return _relayout(db, paper, bp, selection, by, f"removed a question from section {_letter(bp, code)}")


def set_compulsory(db: Session, paper: Paper, question_id: str, on: bool, by: str) -> tuple[PaperVersion, list[str]]:
    _unlocked(paper)
    bp, selection = Blueprint.model_validate(paper.blueprint), _selection(paper)
    spec = _spec_of(bp, section_of(selection, question_id))
    spec.compulsory = [i for i in spec.compulsory if i != question_id] + ([question_id] if on else [])
    return _relayout(db, paper, bp, selection, by, f"{question_id} {'compulsory' if on else 'not compulsory'}")


def move_question(db: Session, paper: Paper, question_id: str, step: int, by: str) -> tuple[PaperVersion, list[str]]:
    """Move a numbered question up (step -1) or down (+1) inside its section."""
    _unlocked(paper)
    bp, selection = Blueprint.model_validate(paper.blueprint), _selection(paper)
    code = section_of(selection, question_id)
    spec, ids = _spec_of(bp, code), selection[code]
    groups = [ids[i:i + spec.parts] for i in range(0, len(ids), spec.parts)]
    at = ids.index(question_id) // spec.parts
    to = at + (1 if step > 0 else -1)
    if not 0 <= to < len(groups):
        raise ValueError("it is already at the " + ("end" if step > 0 else "start"))
    groups[at], groups[to] = groups[to], groups[at]
    selection[code] = [i for g in groups for i in g]
    return _relayout(db, paper, bp, selection, by, f"moved {question_id} {'down' if step > 0 else 'up'}")


def restore(db: Session, paper: Paper, number: int, by: str) -> PaperVersion:
    """Bring back an earlier version's layout and questions as a new version (undo)."""
    _unlocked(paper)
    old = next((v for v in paper.versions if v.number == number), None)
    if old is None:
        raise LookupError(f"no version {number}")
    if old.blueprint:
        paper.blueprint = old.blueprint
    return _render_version(db, paper, {k: list(v) for k, v in old.selection.items()}, note=f"{by}: back to v{number}")


def save_as_default(db: Session, paper: Paper) -> str:
    """Store this paper's layout as its subject's default for new papers."""
    bp = Blueprint.model_validate(paper.blueprint)
    keep = {"name", "title", "instruction", "lead", "type", "count", "attempt", "marks_each", "parts",
            "source", "section", "form", "max_chars"}
    layout = {
        "header": {"time": bp.header.time, **({"total_marks": bp.header.total_marks}
                                              if bp.header.total_marks is not None else {})},
        "target_pages": bp.target_pages,
        "sections": [{k: v for k, v in s.model_dump().items() if k in keep and v is not None} for s in bp.sections],
    }
    return presets.save(db, bp.header.klass, bp.header.subject, bp.language, layout)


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
