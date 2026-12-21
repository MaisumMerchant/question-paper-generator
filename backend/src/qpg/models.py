"""Database schema. Portable between SQLite (local) and Postgres (Supabase)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from . import settings


def _uuid() -> str:
    return uuid.uuid4().hex[:12]


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Cluster(Base):
    """A group of questions that must never appear together in one paper."""

    __tablename__ = "clusters"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: "cls_" + _uuid())
    canonical_id: Mapped[str | None] = mapped_column(String(64))

    questions: Mapped[list["Question"]] = relationship(back_populates="cluster")


class Question(Base):
    __tablename__ = "questions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    klass: Mapped[str] = mapped_column("class", String(8), index=True)  # IX, X, XI, XII
    subject: Mapped[str] = mapped_column(String(40), index=True)
    chapter: Mapped[int] = mapped_column(Integer, index=True)
    chapter_title: Mapped[str | None] = mapped_column(String(200))
    section: Mapped[str] = mapped_column(String(4), index=True)  # A, B, C
    qtype: Mapped[str] = mapped_column(String(12))  # mcq | short | long
    marks: Mapped[float] = mapped_column(Float)
    language: Mapped[str] = mapped_column(String(4), default="en")
    dir: Mapped[str] = mapped_column(String(3), default="ltr")

    stem: Mapped[str] = mapped_column(Text)
    options: Mapped[list | None] = mapped_column(JSON)  # MCQ choices
    parts: Mapped[list | None] = mapped_column(JSON)  # [{label, text, marks}]
    image: Mapped[str | None] = mapped_column(String(300))

    normalized: Mapped[str] = mapped_column(Text)
    exact_hash: Mapped[str] = mapped_column(String(64), index=True)
    template_hash: Mapped[str] = mapped_column(String(64), index=True)

    cluster_id: Mapped[str] = mapped_column(ForeignKey("clusters.id"), index=True)
    match_kind: Mapped[str] = mapped_column(String(12), default="distinct")
    similarity_to_canonical: Mapped[float] = mapped_column(Float, default=1.0)

    years_appeared: Mapped[list] = mapped_column(JSON, default=list)
    group_tags: Mapped[list] = mapped_column(JSON, default=list)
    source: Mapped[str | None] = mapped_column(String(200))
    verified_new_syllabus: Mapped[bool] = mapped_column(Boolean, default=False)
    # approved | draft | flagged | quarantined (older than the edition cutoff)
    status: Mapped[str] = mapped_column(String(12), default="approved", index=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)

    cluster: Mapped[Cluster] = relationship(back_populates="questions")


class Paper(Base):
    __tablename__ = "papers"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: "pap_" + _uuid())
    blueprint: Mapped[dict] = mapped_column(JSON)
    seed: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft | approved
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    versions: Mapped[list["PaperVersion"]] = relationship(
        back_populates="paper", order_by="PaperVersion.number", cascade="all, delete-orphan"
    )

    @property
    def latest(self) -> "PaperVersion | None":
        return self.versions[-1] if self.versions else None


class PaperVersion(Base):
    __tablename__ = "paper_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    paper_id: Mapped[str] = mapped_column(ForeignKey("papers.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    # {"A": [question ids], "B": [...], ...} in print order
    selection: Mapped[dict] = mapped_column(JSON)
    blueprint: Mapped[dict | None] = mapped_column(JSON)  # the layout this version was printed with
    note: Mapped[str | None] = mapped_column(String(300))
    font_pt: Mapped[float | None] = mapped_column(Float)
    pages: Mapped[int | None] = mapped_column(Integer)
    last_page_fill: Mapped[float | None] = mapped_column(Float)
    overflow: Mapped[bool] = mapped_column(Boolean, default=False)
    review_pdf: Mapped[str | None] = mapped_column(String(300))
    print_pdf: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    paper: Mapped[Paper] = relationship(back_populates="versions")


class ReviewLink(Base):
    """A teacher's no-login link to review one paper. The URL carries `id` and its signature."""

    __tablename__ = "review_links"

    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: "rvw_" + _uuid())
    paper_id: Mapped[str] = mapped_column(ForeignKey("papers.id"), index=True)
    teacher: Mapped[str] = mapped_column(String(100))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Preset(Base):
    """A subject's default paper layout saved from the dashboard; it overrides the yaml file's."""

    __tablename__ = "presets"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)  # e.g. "XI Physics", "PST (Urdu)"
    layout: Mapped[dict] = mapped_column(JSON)  # {"header": {...}, "sections": [...]}
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class QuestionEdit(Base):
    """Every change to a question's text, status or figure, with who made it."""

    __tablename__ = "question_edits"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question_id: Mapped[str] = mapped_column(ForeignKey("questions.id"), index=True)
    by: Mapped[str] = mapped_column(String(100))
    before: Mapped[dict] = mapped_column(JSON)
    after: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


_engine = None
_Session: sessionmaker[Session] | None = None


def configure(url: str | None = None) -> sessionmaker[Session]:
    global _engine, _Session
    url = url or settings.DATABASE_URL
    kwargs = {"connect_args": {"check_same_thread": False}} if url.startswith("sqlite") else {}
    _engine = create_engine(url, **kwargs)
    Base.metadata.create_all(_engine)
    _add_missing_columns(_engine)
    _Session = sessionmaker(_engine, expire_on_commit=False)
    return _Session


def _add_missing_columns(engine) -> None:
    """create_all makes new tables but not new columns of existing ones: add those."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have and col.nullable:
                    conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {col.name} {col.type.compile(engine.dialect)}'))


def session() -> Session:
    if _Session is None:
        configure()
    assert _Session is not None
    return _Session()
