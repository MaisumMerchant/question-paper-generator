"""HTTP API. Every frontend (admin UI, teacher review link, WhatsApp bot) calls these."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import models, papers
from .builder import Blueprint
from .ingest import import_records
from .models import Paper, Question

app = FastAPI(title="Question Paper Generator", version="0.1.0")


def get_db() -> Iterator[Session]:
    db = models.session()
    try:
        yield db
    finally:
        db.close()


def _question_out(q: Question) -> dict:
    return {
        "id": q.id,
        "class": q.klass,
        "subject": q.subject,
        "chapter": q.chapter,
        "section": q.section,
        "type": q.qtype,
        "marks": q.marks,
        "language": q.language,
        "dir": q.dir,
        "stem": q.stem,
        "options": q.options,
        "parts": q.parts,
        "image": q.image,
        "cluster_id": q.cluster_id,
        "match_kind": q.match_kind,
        "similarity_to_canonical": q.similarity_to_canonical,
        "years_appeared": q.years_appeared,
        "group_tags": q.group_tags,
        "status": q.status,
    }


def _paper_out(p: Paper, warnings: list[str] | None = None) -> dict:
    v = p.latest
    out = {
        "id": p.id,
        "status": p.status,
        "seed": p.seed,
        "blueprint": p.blueprint,
        "versions": len(p.versions),
        "warnings": warnings or [],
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
            "review_pdf": f"/papers/{p.id}/review.pdf",
            "print_pdf": f"/papers/{p.id}/print.pdf",
        }
    return out


def _paper(db: Session, paper_id: str) -> Paper:
    p = db.get(Paper, paper_id)
    if p is None:
        raise HTTPException(404, "paper not found")
    return p


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.post("/questions/import")
def import_questions(records: list[dict], db: Session = Depends(get_db)) -> dict:
    return import_records(db, records).as_dict()


@app.get("/questions")
def list_questions(
    klass: str | None = None,
    subject: str | None = None,
    chapter: int | None = None,
    status: str | None = "approved",
    limit: int = 200,
    db: Session = Depends(get_db),
) -> list[dict]:
    stmt = select(Question)
    if klass:
        stmt = stmt.where(Question.klass == klass)
    if subject:
        stmt = stmt.where(Question.subject == subject)
    if chapter is not None:
        stmt = stmt.where(Question.chapter == chapter)
    if status:
        stmt = stmt.where(Question.status == status)
    return [_question_out(q) for q in db.scalars(stmt.order_by(Question.id).limit(limit))]


@app.get("/questions/stats")
def question_stats(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.execute(
        select(Question.klass, Question.subject, Question.qtype, Question.status, func.count())
        .group_by(Question.klass, Question.subject, Question.qtype, Question.status)
        .order_by(Question.klass, Question.subject)
    ).all()
    return [{"class": k, "subject": s, "type": t, "status": st, "count": n} for k, s, t, st, n in rows]


class QuestionEdit(BaseModel):
    stem: str | None = None
    options: list[str] | None = None
    status: str | None = None


@app.patch("/questions/{question_id}")
def edit_question(question_id: str, edit: QuestionEdit, db: Session = Depends(get_db)) -> dict:
    """Typo fixes. Hashes are left alone so the fixed text still matches its source."""
    q = db.get(Question, question_id)
    if q is None:
        raise HTTPException(404, "question not found")
    for k, v in edit.model_dump(exclude_none=True).items():
        setattr(q, k, v)
    db.commit()
    return _question_out(q)


class PaperRequest(BaseModel):
    blueprint: Blueprint
    seed: int | None = None


@app.post("/papers")
def create_paper(req: PaperRequest, db: Session = Depends(get_db)) -> dict:
    paper, warnings = papers.create(db, req.blueprint, req.seed)
    return _paper_out(paper, warnings)


@app.get("/papers/{paper_id}")
def get_paper(paper_id: str, db: Session = Depends(get_db)) -> dict:
    return _paper_out(_paper(db, paper_id))


class SwapRequest(BaseModel):
    question_id: str


@app.post("/papers/{paper_id}/swap")
def swap_question(paper_id: str, req: SwapRequest, db: Session = Depends(get_db)) -> dict:
    p = _paper(db, paper_id)
    try:
        papers.swap_question(db, p, req.question_id)
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except (KeyError, LookupError) as e:
        raise HTTPException(422, str(e))
    return _paper_out(p)


@app.post("/papers/{paper_id}/render")
def rerender_paper(paper_id: str, db: Session = Depends(get_db)) -> dict:
    p = _paper(db, paper_id)
    papers.rerender(db, p)
    return _paper_out(p)


@app.post("/papers/{paper_id}/approve")
def approve_paper(paper_id: str, db: Session = Depends(get_db)) -> dict:
    return _paper_out(papers.approve(db, _paper(db, paper_id)))


def _pdf(path: str | None) -> FileResponse:
    if not path or not Path(path).is_file():
        raise HTTPException(404, "pdf not rendered")
    return FileResponse(path, media_type="application/pdf", filename=Path(path).name)


@app.get("/papers/{paper_id}/review.pdf")
def review_pdf(paper_id: str, db: Session = Depends(get_db)) -> FileResponse:
    v = _paper(db, paper_id).latest
    return _pdf(v.review_pdf if v else None)


@app.get("/papers/{paper_id}/print.pdf")
def print_pdf(paper_id: str, db: Session = Depends(get_db)) -> FileResponse:
    v = _paper(db, paper_id).latest
    return _pdf(v.print_pdf if v else None)
