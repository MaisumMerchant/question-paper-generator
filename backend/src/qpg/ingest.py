"""Import question records into the clean bank.

Every record passes through: validation -> edition cutoff -> dedup -> store.
The input format (QuestionIn) is what the PDF-extraction pipeline will emit.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .dedup import Candidate, Corpus, Deduplicator, Fingerprint, Match
from .editions import EditionPolicy, default_policy
from .models import Cluster, Question
from .normalize import direction, full_text


class Part(BaseModel):
    label: str = ""
    text: str
    marks: float | None = None


class QuestionIn(BaseModel):
    id: str | None = None
    klass: str = Field(alias="class", pattern=r"^(IX|X|XI|XII)$")
    subject: str
    chapter: int
    chapter_title: str | None = None
    section: str = Field(pattern=r"^[A-E]$")
    type: Literal["mcq", "short", "long"]
    marks: float
    language: Literal["en", "ur", "sd", "ar"] = "en"
    stem: str = Field(min_length=1)
    options: list[str] | None = None
    parts: list[Part] | None = None
    image: str | None = None
    years_appeared: list[int] = Field(default_factory=list)
    group_tags: list[str] = Field(default_factory=list)
    source: str | None = None
    verified_new_syllabus: bool = False
    # e.g. the question depends on a figure that has not been attached yet
    needs_review: bool = False

    model_config = {"populate_by_name": True}

    @model_validator(mode="after")
    def _mcq_has_options(self) -> "QuestionIn":
        if self.type == "mcq" and not self.options:
            raise ValueError("an mcq needs options")
        return self


@dataclass
class ImportReport:
    added: int = 0
    merged: int = 0  # exact / near-exact duplicates folded into an existing row
    clustered: int = 0  # stored, but joined an existing cluster
    quarantined: int = 0
    flagged: int = 0
    errors: list[str] = field(default_factory=list)
    kinds: Counter = field(default_factory=Counter)
    details: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "added": self.added,
            "merged": self.merged,
            "clustered": self.clustered,
            "quarantined": self.quarantined,
            "flagged": self.flagged,
            "by_match": dict(self.kinds),
            "errors": self.errors,
            "details": self.details,
        }


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


class Importer:
    def __init__(self, db: Session, policy: EditionPolicy | None = None, dedup: Deduplicator | None = None):
        self.db = db
        self.policy = policy or default_policy()
        self.dedup = dedup or Deduplicator()
        self._pools: dict[tuple, tuple[list[Candidate], Corpus]] = {}
        self._rows: dict[str, Question] = {}
        # Edited rows keep their original hashes: a re-import of the old text merges into them.
        self._edited: dict[tuple, Candidate] = {}

    def _pool(self, q: QuestionIn) -> tuple[list[Candidate], Corpus]:
        """Existing questions a new one could duplicate: same class, subject, language, type."""
        key = (q.klass, q.subject, q.language, q.type)
        if key not in self._pools:
            rows = self.db.scalars(
                select(Question).where(
                    Question.klass == q.klass,
                    Question.subject == q.subject,
                    Question.language == q.language,
                    Question.qtype == q.type,
                )
            ).all()
            pool, corpus = [], Corpus()
            for r in rows:
                self._rows[r.id] = r
                fp = Fingerprint.of(full_text(r.stem, r.options, r.parts), r.language)
                cand = Candidate(r.id, r.cluster_id, fp)
                pool.append(cand)
                corpus.add(fp)
                if r.exact_hash != fp.exact_hash:
                    self._edited[(*key, r.exact_hash)] = cand
            self._pools[key] = (pool, corpus)
        return self._pools[key]

    def _status(self, q: QuestionIn | Question, years: list[int], verified: bool) -> str:
        ok = self.policy.is_new_book(q.klass, q.subject, years, verified)
        return "approved" if ok else "quarantined"

    def add(self, raw: dict | QuestionIn, report: ImportReport) -> None:
        q = raw if isinstance(raw, QuestionIn) else QuestionIn.model_validate(raw)
        parts = [p.model_dump() for p in q.parts] if q.parts else None
        fp = Fingerprint.of(full_text(q.stem, q.options, parts), q.language)
        pool, corpus = self._pool(q)
        edited = self._edited.get((q.klass, q.subject, q.language, q.type, fp.exact_hash))
        match = Match("exact", 1.0, edited) if edited else self.dedup.classify(fp, pool, corpus)
        report.kinds[match.kind] += 1

        if not match.stores_new_row:
            row = self._rows[match.candidate.id]  # type: ignore[union-attr]
            row.years_appeared = sorted(set(row.years_appeared) | set(q.years_appeared))
            row.group_tags = sorted(set(row.group_tags) | set(q.group_tags))
            row.verified_new_syllabus = row.verified_new_syllabus or q.verified_new_syllabus
            if row.status == "quarantined":
                row.status = self._status(row, row.years_appeared, row.verified_new_syllabus)
            report.merged += 1
            report.details.append({"kind": match.kind, "score": round(match.score, 3), "into": row.id})
            return

        if match.candidate is not None:
            cluster_id = match.candidate.cluster_id
            report.clustered += 1
        else:
            cluster = Cluster()
            self.db.add(cluster)
            self.db.flush()
            cluster_id = cluster.id

        qid = q.id or f"{q.klass}-{_slug(q.subject)}-ch{q.chapter}-{q.section}-{fp.exact_hash[:8]}".lower()
        status = self._status(q, q.years_appeared, q.verified_new_syllabus)
        if status == "approved" and q.needs_review:
            status = "flagged"
        row = Question(
            id=qid,
            klass=q.klass,
            subject=q.subject,
            chapter=q.chapter,
            chapter_title=q.chapter_title,
            section=q.section,
            qtype=q.type,
            marks=q.marks,
            language=q.language,
            dir=direction(q.language),
            stem=q.stem,
            options=q.options,
            parts=parts,
            image=q.image,
            normalized=fp.normalized,
            exact_hash=fp.exact_hash,
            template_hash=fp.template_hash,
            cluster_id=cluster_id,
            match_kind=match.kind,
            similarity_to_canonical=round(match.score, 4) if match.candidate else 1.0,
            years_appeared=sorted(set(q.years_appeared)),
            group_tags=sorted(set(q.group_tags)),
            source=q.source,
            verified_new_syllabus=q.verified_new_syllabus,
            status=status,
        )
        self.db.add(row)
        self.db.flush()
        if match.candidate is None:
            self.db.get(Cluster, cluster_id).canonical_id = qid  # type: ignore[union-attr]
        self._rows[qid] = row
        pool.append(Candidate(qid, cluster_id, fp))
        corpus.add(fp)
        report.added += 1
        if status == "quarantined":
            report.quarantined += 1
        elif status == "flagged":
            report.flagged += 1
        report.details.append(
            {"kind": match.kind, "score": round(match.score, 3), "id": qid, "cluster": cluster_id, "status": status}
        )


def import_records(db: Session, records: list[dict], policy: EditionPolicy | None = None) -> ImportReport:
    importer = Importer(db, policy)
    report = ImportReport()
    for i, rec in enumerate(records):
        try:
            with db.begin_nested():
                importer.add(rec, report)
        except Exception as e:  # one bad record must not sink the batch
            report.errors.append(f"record {i}: {e}")
            importer._pools.clear()  # rolled-back rows may be cached
            importer._rows.clear()
            importer._edited.clear()
    db.commit()
    return report
