"""HTTP API and pages. Every frontend (admin dashboard, teacher review link,
later the WhatsApp bot) calls these same routes.

  /admin                 dashboard page (admin key: ?key=..., then a cookie)
  /r/<token>             a teacher's review page (signed link, no login)
  /papers, /questions    admin JSON API (X-Admin-Key header or the cookie)
  /r/<token>/api/...     the teacher's slice of it, limited to one paper
"""

from __future__ import annotations

import hmac
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import links, models, papers, settings, wording
from .builder import Blueprint, candidates, marks_each, section_marks
from .normalize import RTL_LANGUAGES
from .presets import LANGUAGE_NAMES
from .ingest import import_records
from .models import Paper, Question, ReviewLink

WEB_DIR = Path(__file__).resolve().parent / "web"
ADMIN_COOKIE = "qpg_admin"

app = FastAPI(title="Question Paper Generator", version="0.2.0")


def get_db() -> Iterator[Session]:
    db = models.session()
    try:
        yield db
    finally:
        db.close()


def require_admin(request: Request) -> None:
    given = request.headers.get("x-admin-key") or request.cookies.get(ADMIN_COOKIE) or ""
    if not hmac.compare_digest(given, settings.admin_key()):
        raise HTTPException(401, "admin key required")


admin = APIRouter(dependencies=[Depends(require_admin)])
teacher = APIRouter(prefix="/r/{token}/api")


# ---------- shapes ----------

def _question_out(q: Question) -> dict:
    return {
        "id": q.id,
        "class": q.klass,
        "subject": q.subject,
        "chapter": q.chapter,
        "chapter_title": q.chapter_title,
        "section": q.section,
        "type": q.qtype,
        "marks": q.marks,
        "language": q.language,
        "dir": q.dir,
        "stem": q.stem,
        "options": q.options,
        "parts": q.parts,
        "image": f"/{q.image}" if q.image else None,
        "cluster_id": q.cluster_id,
        "match_kind": q.match_kind,
        "similarity_to_canonical": q.similarity_to_canonical,
        "years_appeared": q.years_appeared,
        "group_tags": q.group_tags,
        "source": q.source,
        "status": q.status,
    }


def _paper_out(db: Session, p: Paper, base: str, warnings: list[str] | None = None) -> dict:
    """`base` is where this caller reaches the paper's files: /papers/<id> or /r/<token>/api.
    Sections come with the words they print (title, instruction, numbers) so a page can
    show the paper as it prints."""
    v = p.latest
    bp = Blueprint.model_validate(p.blueprint)
    out = {
        "id": p.id,
        "status": p.status,
        "seed": p.seed,
        "blueprint": p.blueprint,
        "created_at": p.created_at.isoformat(),
        "versions": [{"number": x.number, "note": x.note, "created_at": x.created_at.isoformat()}
                     for x in p.versions],
        "warnings": warnings or [],
        "dir": "rtl" if bp.language in RTL_LANGUAGES else "ltr",
        "head": wording.header_lines(bp),
        "total_marks": bp.total_marks(),
        "marks_sum": sum(section_marks(s) for s in bp.sections),
        "chapter_names": _chapter_names(db, bp),
    }
    if v:
        out["latest"] = {
            "number": v.number,
            "note": v.note,
            "selection": v.selection,
            "font_pt": v.font_pt,
            "pages": v.pages,
            "last_page_fill": v.last_page_fill,
            "overflow": v.overflow,
            "review_pdf": f"{base}/review.pdf?v={v.number}",
            "print_pdf": f"{base}/print.pdf?v={v.number}",
            "page_images": [f"{base}/pages/{n}.png?v={v.number}" for n in range(1, (v.pages or 0) + 1)],
        }
        out["notes"] = papers.layout_notes(v, bp.target_pages)
        out["sections"] = []
        for i, s in enumerate(bp.sections):
            ids = v.selection.get(s.code, [])
            qs = [_question_out(db.get(Question, x)) for x in ids]
            if len(ids) < s.needed:
                out["notes"].append(f"{wording.section_title(bp, i)}: the bank has only {len(ids)} of the "
                                    f"{s.needed} questions this section needs.")
            out["sections"].append({
                "code": s.code,
                "spec": s.model_dump(),
                "title": wording.section_title(bp, i),
                "instruction": wording.section_instruction(bp, s),
                "auto_instruction": wording.section_instruction(bp, s.model_copy(update={"instruction": None})),
                "marks": section_marks(s),
                "marks_each": marks_each(s),
                "objective": s.objective,
                "questions": qs,
                "items": [{"number": wording.question_number(bp, s, n + 1),
                           "compulsory": bool(set(ids[k:k + s.parts]) & set(s.compulsory)),
                           "questions": qs[k:k + s.parts]}
                          for n, k in enumerate(range(0, len(ids), s.parts))],
            })
    return out


def _chapter_names(db: Session, bp: Blueprint) -> dict[int, str]:
    rows = db.execute(
        select(Question.chapter, func.max(Question.chapter_title))
        .where(Question.klass == bp.header.klass, Question.subject == bp.header.subject,
               Question.language == bp.language)
        .group_by(Question.chapter)
    ).all()
    return {ch: title or "" for ch, title in rows}


def _paper(db: Session, paper_id: str) -> Paper:
    p = db.get(Paper, paper_id)
    if p is None:
        raise HTTPException(404, "paper not found")
    return p


def _link_out(link: ReviewLink, p: Paper) -> dict:
    return {"id": link.id, "teacher": link.teacher, "revoked": link.revoked,
            "created_at": link.created_at.isoformat(), "url": links.url(link),
            "whatsapp": links.whatsapp_share(link, p)}


def _pdf(path: str | None) -> FileResponse:
    if not path or not Path(path).is_file():
        raise HTTPException(404, "pdf not rendered")
    return FileResponse(path, media_type="application/pdf", filename=Path(path).name)


def _page(p: Paper, n: int) -> FileResponse:
    if p.latest is None:
        raise HTTPException(404, "not rendered")
    try:
        return FileResponse(papers.page_image(p.latest, n), media_type="image/png")
    except IndexError:
        raise HTTPException(404, "no such page")


class _Errors:
    """Map paper-action errors onto HTTP codes."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, kind, err, tb) -> bool:
        if err is None:
            return False
        if isinstance(err, papers.Locked):
            raise HTTPException(409, str(err))
        if isinstance(err, (KeyError, LookupError, ValueError)):
            raise HTTPException(422, str(err).strip("'\""))
        return False


# ---------- requests ----------

class SwapRequest(BaseModel):
    question_id: str
    replacement_id: str | None = None


class EditRequest(BaseModel):
    question_id: str
    stem: str | None = None
    options: list[str] | None = None


class OwnQuestion(BaseModel):
    question_id: str
    stem: str
    options: list[str] | None = None


class QuestionPatch(BaseModel):
    stem: str | None = None
    options: list[str] | None = None
    status: Literal["approved", "flagged", "rejected"] | None = None


class PaperRequest(BaseModel):
    blueprint: Blueprint
    seed: int | None = None


class LinkRequest(BaseModel):
    teacher: str


class NewPaper(BaseModel):
    model_config = {"populate_by_name": True}
    klass: str = Field(alias="class")
    subject: str
    language: str = "en"
    chapters: list[int] | None = None
    module: str | int | None = None
    seed: int | None = None


class Layout(BaseModel):
    """Any of these; what is left out stays as it is."""
    header: dict | None = None
    target_pages: int | None = None
    chapters: list[int] | None = None
    sections: list[dict] | None = None


class QuestionRef(BaseModel):
    question_id: str


class CompulsoryRequest(BaseModel):
    question_id: str
    on: bool = True


class MoveRequest(BaseModel):
    question_id: str
    step: int


class RestoreRequest(BaseModel):
    number: int


# ---------- shared paper actions (admin and teacher) ----------

def _candidates(db: Session, p: Paper, question_id: str, limit: int) -> list[dict]:
    with _Errors():
        bp = Blueprint.model_validate(p.blueprint)
        pool = candidates(db, bp, {k: list(v) for k, v in p.latest.selection.items()}, question_id)
    return [_question_out(q) for q in pool[:limit]]


def _swap(db: Session, p: Paper, req: SwapRequest, by: str) -> None:
    with _Errors():
        papers.swap_question(db, p, req.question_id, req.replacement_id, by=by)


def _edit(db: Session, p: Paper, req: EditRequest, by: str) -> None:
    with _Errors():
        papers.edit_in_paper(db, p, req.question_id, by, stem=req.stem, options=req.options)


def _own(db: Session, p: Paper, req: OwnQuestion, by: str) -> None:
    with _Errors():
        papers.replace_with_own(db, p, req.question_id, by, req.stem, req.options)


async def _image(db: Session, p: Paper, question_id: str, file: UploadFile, by: str) -> None:
    data = await file.read()
    with _Errors():
        papers.image_in_paper(db, p, question_id, data, file.content_type or "", by)


def _act(db: Session, p: Paper, by: str, action: str, req: BaseModel) -> None:
    """The layout actions, the same for the admin and a teacher."""
    with _Errors():
        if action == "layout":
            papers.change_layout(db, p, req.model_dump(exclude_none=True), by)
        elif action == "remove":
            papers.remove_question(db, p, req.question_id, by)
        elif action == "compulsory":
            papers.set_compulsory(db, p, req.question_id, req.on, by)
        elif action == "move":
            papers.move_question(db, p, req.question_id, req.step, by)
        elif action == "restore":
            papers.restore(db, p, req.number, by)


def _approve(db: Session, p: Paper, by: str) -> None:
    with _Errors():
        papers.approve(db, p, by)


# ---------- pages ----------

@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/", include_in_schema=False)
def home() -> RedirectResponse:  # the bare address opens the dashboard (which asks for the key if needed)
    return RedirectResponse("/admin", status_code=307)


@app.get("/admin")
def admin_page(key: str | None = None) -> Response:
    if key is not None:  # remember the key in a cookie, then drop it from the address bar
        resp = RedirectResponse("/admin", status_code=303)
        resp.set_cookie(ADMIN_COOKIE, key, httponly=True, samesite="lax", max_age=180 * 24 * 3600)
        return resp
    return FileResponse(WEB_DIR / "admin.html", headers={"Cache-Control": "no-cache"})


@app.get("/r/{token}")
def review_page(token: str, db: Session = Depends(get_db)) -> FileResponse:
    if links.resolve(db, token) is None:
        return FileResponse(WEB_DIR / "expired.html", status_code=404)
    return FileResponse(WEB_DIR / "review.html", headers={"Cache-Control": "no-cache"})


@app.get("/static/{name}")
def static(name: str) -> FileResponse:
    path = WEB_DIR / name
    if path.suffix not in {".css", ".js"} or path.parent != WEB_DIR or not path.is_file():
        raise HTTPException(404)
    # "no-cache": browsers keep the file but check for a newer one (ETag), so an
    # update reaches teachers' phones on their next visit.
    return FileResponse(path, headers={"Cache-Control": "no-cache"})


FONTS_DIR = Path(__file__).resolve().parent / "render" / "fonts"


@app.get("/fonts/{name}")
def font(name: str) -> FileResponse:
    """The paper's fonts, so Urdu and Sindhi read on phones the way they print."""
    path = FONTS_DIR / name
    if path.suffix != ".ttf" or path.parent != FONTS_DIR or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="font/ttf", headers={"Cache-Control": "public, max-age=2592000"})


@app.get("/images/{name}")
def image(name: str) -> FileResponse:
    path = settings.STORAGE_DIR / "images" / name
    if "/" in name or "\\" in name or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


# ---------- teacher API: one paper, through a signed link ----------

def _link(token: str, db: Session = Depends(get_db)) -> ReviewLink:
    link = links.resolve(db, token)
    if link is None:
        raise HTTPException(404, "this review link is not valid any more")
    return link


@teacher.get("")
def t_paper(token: str, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    out = _paper_out(db, _paper(db, link.paper_id), f"/r/{token}/api")
    out["teacher"] = link.teacher
    return out


@teacher.get("/candidates/{question_id}")
def t_candidates(question_id: str, limit: int = 30, link: ReviewLink = Depends(_link),
                 db: Session = Depends(get_db)) -> list[dict]:
    return _candidates(db, _paper(db, link.paper_id), question_id, limit)


@teacher.post("/swap")
def t_swap(token: str, req: SwapRequest, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    p = _paper(db, link.paper_id)
    _swap(db, p, req, link.teacher)
    return t_paper(token, link, db)


@teacher.post("/edit")
def t_edit(token: str, req: EditRequest, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    p = _paper(db, link.paper_id)
    _edit(db, p, req, link.teacher)
    return t_paper(token, link, db)


@teacher.post("/own")
def t_own(token: str, req: OwnQuestion, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    p = _paper(db, link.paper_id)
    _own(db, p, req, link.teacher)
    return t_paper(token, link, db)


@teacher.post("/image")
async def t_image(token: str, question_id: str = Form(...), file: UploadFile = File(...),
                  link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    p = _paper(db, link.paper_id)
    await _image(db, p, question_id, file, link.teacher)
    return t_paper(token, link, db)


@teacher.post("/approve")
def t_approve(token: str, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    _approve(db, _paper(db, link.paper_id), link.teacher)
    return t_paper(token, link, db)


@teacher.post("/layout")
def t_layout(token: str, req: Layout, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, link.paper_id), link.teacher, "layout", req)
    return t_paper(token, link, db)


@teacher.post("/remove")
def t_remove(token: str, req: QuestionRef, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, link.paper_id), link.teacher, "remove", req)
    return t_paper(token, link, db)


@teacher.post("/compulsory")
def t_compulsory(token: str, req: CompulsoryRequest, link: ReviewLink = Depends(_link),
                 db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, link.paper_id), link.teacher, "compulsory", req)
    return t_paper(token, link, db)


@teacher.post("/move")
def t_move(token: str, req: MoveRequest, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, link.paper_id), link.teacher, "move", req)
    return t_paper(token, link, db)


@teacher.post("/restore")
def t_restore(token: str, req: RestoreRequest, link: ReviewLink = Depends(_link),
              db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, link.paper_id), link.teacher, "restore", req)
    return t_paper(token, link, db)


@teacher.get("/review.pdf")
def t_review_pdf(link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> FileResponse:
    v = _paper(db, link.paper_id).latest
    return _pdf(v.review_pdf if v else None)


@teacher.get("/print.pdf")
def t_print_pdf(link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> FileResponse:
    v = _paper(db, link.paper_id).latest
    return _pdf(v.print_pdf if v else None)


@teacher.get("/pages/{n}.png")
def t_page(n: int, link: ReviewLink = Depends(_link), db: Session = Depends(get_db)) -> FileResponse:
    return _page(_paper(db, link.paper_id), n)


# ---------- admin API ----------

@admin.post("/questions/import")
def import_questions(records: list[dict], db: Session = Depends(get_db)) -> dict:
    return import_records(db, records).as_dict()


@admin.get("/questions")
def list_questions(
    klass: str | None = None,
    subject: str | None = None,
    chapter: int | None = None,
    language: str | None = None,
    status: str | None = "approved",
    limit: int = 200,
    offset: int = 0,
    db: Session = Depends(get_db),
) -> dict:
    stmt = select(Question)
    if klass:
        stmt = stmt.where(Question.klass == klass)
    if subject:
        stmt = stmt.where(Question.subject == subject)
    if chapter is not None:
        stmt = stmt.where(Question.chapter == chapter)
    if language:
        stmt = stmt.where(Question.language == language)
    if status:
        stmt = stmt.where(Question.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(stmt.order_by(Question.klass, Question.subject, Question.chapter, Question.id)
                      .offset(offset).limit(limit))
    return {"total": total, "items": [_question_out(q) for q in rows]}


@admin.get("/questions/stats")
def question_stats(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.execute(
        select(Question.klass, Question.subject, Question.qtype, Question.status, func.count())
        .group_by(Question.klass, Question.subject, Question.qtype, Question.status)
        .order_by(Question.klass, Question.subject)
    ).all()
    return [{"class": k, "subject": s, "type": t, "status": st, "count": n} for k, s, t, st, n in rows]




@admin.get("/status")
def status() -> dict:
    """The address review links use right now; local-only until a tunnel is up."""
    url = settings.PUBLIC_URL
    return {"public_url": url, "local_only": url.startswith(("http://127.", "http://localhost"))}





@admin.get("/catalog")
def catalog(db: Session = Depends(get_db)) -> dict:
    """What a paper can be built from: class -> subject -> language and chapters, with
    approved question counts per type. A subject taught in two languages (PST in
    English and in Urdu) gets one entry per language, labelled with the language."""
    rows = db.execute(
        select(Question.klass, Question.subject, Question.language, Question.chapter,
               func.max(Question.chapter_title), Question.qtype, func.count())
        .where(Question.status == "approved")
        .group_by(Question.klass, Question.subject, Question.language, Question.chapter, Question.qtype)
    ).all()
    found: dict = {}
    for k, s, lang, ch, title, t, n in rows:
        chapters = found.setdefault((k, s, lang), {})
        c = chapters.setdefault(ch, {"number": ch, "title": title, "mcq": 0, "short": 0, "long": 0})
        c["title"] = c["title"] or title
        c[t] = n
    languages = Counter((k, s) for k, s, _ in found)
    out: dict = {}
    for (k, s, lang), chs in found.items():
        label = s if languages[(k, s)] == 1 else f"{s} ({LANGUAGE_NAMES.get(lang, lang)})"
        out.setdefault(k, {})[label] = {"subject": s, "language": lang,
                                        "chapters": sorted(chs.values(), key=lambda c: c["number"])}
    return out


@admin.patch("/questions/{question_id}")
def edit_question(question_id: str, edit: QuestionPatch, db: Session = Depends(get_db)) -> dict:
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "question not found")
    with _Errors():
        papers.edit_question(db, q, "admin", stem=edit.stem, options=edit.options, status=edit.status)
    return _question_out(q)


@admin.post("/questions/{question_id}/image")
async def question_image(question_id: str, file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict:
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "question not found")
    data = await file.read()
    with _Errors():
        papers.save_image(db, q, data, file.content_type or "", "admin")
    return _question_out(q)


@admin.get("/papers")
def list_papers(db: Session = Depends(get_db)) -> list[dict]:
    out = []
    for p in db.scalars(select(Paper).order_by(Paper.created_at.desc()).limit(200)):
        h = p.blueprint["header"]
        v = p.latest
        out.append({"id": p.id, "status": p.status, "class": h["class"], "subject": h["subject"],
                    "module": h.get("module"), "created_at": p.created_at.isoformat(),
                    "versions": len(p.versions), "pages": v.pages if v else None,
                    "overflow": v.overflow if v else None})
    return out


@admin.post("/papers")
def create_paper(req: PaperRequest, db: Session = Depends(get_db)) -> dict:
    with _Errors():
        paper, warnings = papers.create(db, req.blueprint, req.seed)
    return _paper_out(db, paper, f"/papers/{paper.id}", warnings)


@admin.post("/papers/new")
def new_paper(req: NewPaper, db: Session = Depends(get_db)) -> dict:
    """A paper in the subject's default layout, ready to edit."""
    with _Errors():
        paper, warnings = papers.new_paper(db, req.klass, req.subject, req.language, req.chapters, req.module,
                                           req.seed)
    return _paper_out(db, paper, f"/papers/{paper.id}", warnings)


@admin.post("/papers/{paper_id}/save-default")
def save_default(paper_id: str, db: Session = Depends(get_db)) -> dict:
    """New papers of this class and subject start from this paper's layout."""
    return {"saved_as": papers.save_as_default(db, _paper(db, paper_id))}


@admin.post("/papers/{paper_id}/layout")
def layout(paper_id: str, req: Layout, db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, paper_id), "admin", "layout", req)
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/remove")
def remove(paper_id: str, req: QuestionRef, db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, paper_id), "admin", "remove", req)
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/compulsory")
def compulsory(paper_id: str, req: CompulsoryRequest, db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, paper_id), "admin", "compulsory", req)
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/move")
def move(paper_id: str, req: MoveRequest, db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, paper_id), "admin", "move", req)
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/restore")
def restore(paper_id: str, req: RestoreRequest, db: Session = Depends(get_db)) -> dict:
    _act(db, _paper(db, paper_id), "admin", "restore", req)
    return get_paper(paper_id, db)


@admin.get("/papers/{paper_id}")
def get_paper(paper_id: str, db: Session = Depends(get_db)) -> dict:
    return _paper_out(db, _paper(db, paper_id), f"/papers/{paper_id}")


@admin.get("/papers/{paper_id}/candidates/{question_id}")
def paper_candidates(paper_id: str, question_id: str, limit: int = 30, db: Session = Depends(get_db)) -> list[dict]:
    return _candidates(db, _paper(db, paper_id), question_id, limit)


@admin.post("/papers/{paper_id}/swap")
def swap_question(paper_id: str, req: SwapRequest, db: Session = Depends(get_db)) -> dict:
    p = _paper(db, paper_id)
    _swap(db, p, req, "admin")
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/edit")
def edit_in_paper(paper_id: str, req: EditRequest, db: Session = Depends(get_db)) -> dict:
    p = _paper(db, paper_id)
    _edit(db, p, req, "admin")
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/own")
def own_question(paper_id: str, req: OwnQuestion, db: Session = Depends(get_db)) -> dict:
    p = _paper(db, paper_id)
    _own(db, p, req, "admin")
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/image")
async def paper_image(paper_id: str, question_id: str = Form(...), file: UploadFile = File(...),
                      db: Session = Depends(get_db)) -> dict:
    p = _paper(db, paper_id)
    await _image(db, p, question_id, file, "admin")
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/render")
def rerender_paper(paper_id: str, db: Session = Depends(get_db)) -> dict:
    with _Errors():
        papers.rerender(db, _paper(db, paper_id))
    return get_paper(paper_id, db)


@admin.post("/papers/{paper_id}/approve")
def approve_paper(paper_id: str, db: Session = Depends(get_db)) -> dict:
    _approve(db, _paper(db, paper_id), "admin")
    return get_paper(paper_id, db)


@admin.get("/papers/{paper_id}/review.pdf")
def review_pdf(paper_id: str, db: Session = Depends(get_db)) -> FileResponse:
    v = _paper(db, paper_id).latest
    return _pdf(v.review_pdf if v else None)


@admin.get("/papers/{paper_id}/print.pdf")
def print_pdf(paper_id: str, db: Session = Depends(get_db)) -> FileResponse:
    v = _paper(db, paper_id).latest
    return _pdf(v.print_pdf if v else None)


@admin.get("/papers/{paper_id}/pages/{n}.png")
def paper_page(paper_id: str, n: int, db: Session = Depends(get_db)) -> FileResponse:
    return _page(_paper(db, paper_id), n)


@admin.get("/papers/{paper_id}/links")
def paper_links(paper_id: str, db: Session = Depends(get_db)) -> list[dict]:
    p = _paper(db, paper_id)
    rows = db.scalars(select(ReviewLink).where(ReviewLink.paper_id == paper_id).order_by(ReviewLink.created_at))
    return [_link_out(link, p) for link in rows]


@admin.post("/papers/{paper_id}/links")
def create_link(paper_id: str, req: LinkRequest, db: Session = Depends(get_db)) -> dict:
    p = _paper(db, paper_id)
    return _link_out(links.create(db, p, req.teacher), p)


@admin.delete("/links/{link_id}")
def revoke_link(link_id: str, db: Session = Depends(get_db)) -> dict:
    link = db.get(ReviewLink, link_id)
    if link is None:
        raise HTTPException(404, "link not found")
    link.revoked = True
    db.commit()
    return _link_out(link, _paper(db, link.paper_id))


app.include_router(admin)
app.include_router(teacher)
