"""Turn per-page extraction results into question records for the importer.

Pages are read in order so that context printed once carries forward: the
subject in the running header, the chapter and section headings, and a
question that runs over onto the next page.
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field

from .registry import Source

SUBJECTS = {
    "PHYSICS": "Physics",
    "CHEMISTRY": "Chemistry",
    "BIOLOGY": "Biology",
    "BOTANY": "Biology",
    "ZOOLOGY": "Biology",
    "MATHEMATICS": "Maths",
    "MATHS": "Maths",
    "MATH": "Maths",
    "COMPUTER": "Computer",
    "COMPUTER SCIENCE": "Computer",
    "COMPUTER STUDIES": "Computer",
    "ENGLISH": "English",
    "PAKISTAN STUDIES": "PST",
    "PAK STUDIES": "PST",
}

SECTION_FOR_BOOK_TYPE = {"mcq": "A", "short": "B", "numerical": "B", "long": "C"}
TYPE_FOR_SECTION = {"A": "mcq", "B": "short", "C": "long"}
# Placeholder marks per section; blueprints set the marks actually printed.
DEFAULT_MARKS = {"A": 1, "B": 4, "C": 10}


def subject_name(header: str) -> str | None:
    h = " ".join(header.upper().replace("&", " ").split())
    if not h:
        return None
    for k, v in SUBJECTS.items():
        if h == k or h.endswith(" " + k) or h.startswith(k + " "):
            return v
    return h.title()


@dataclass
class AssembleReport:
    records: list[dict] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    pages: int = 0
    missing_pages: list[int] = field(default_factory=list)

    def summary(self) -> str:
        by = Counter((r["subject"], r["section"]) for r in self.records)
        lines = [f"{self.pages} page(s) read, {len(self.records)} question record(s)"]
        lines += [f"  {s} section {sec}: {n}" for (s, sec), n in sorted(by.items())]
        if self.skipped:
            lines.append("  skipped: " + ", ".join(f"{k} {v}" for k, v in self.skipped.items()))
        if self.missing_pages:
            lines.append(f"  pages not extracted yet: {len(self.missing_pages)}")
        return "\n".join(lines)


def _pages(src: Source, total: int, report: AssembleReport, wanted: set[int] | None = None):
    for n in range(1, total + 1):
        path = src.extracted_dir / f"p{n:04d}.json"
        if not path.exists():
            if wanted is None or n in wanted:
                report.missing_pages.append(n)
            continue
        report.pages += 1
        yield n, json.loads(path.read_text(encoding="utf-8"))


def _record(src: Source, subject: str, chapter: int, title: str, section: str, q: dict, page: int,
            years: list[int], book: bool) -> dict:
    options = [o for o in q.get("options", []) if o.strip()]
    qtype = "mcq" if options else ("short" if section == "A" else TYPE_FOR_SECTION[section])
    rec = {
        "class": src.klass,
        "subject": subject,
        "chapter": chapter,
        "chapter_title": title or None,
        "section": section,
        "type": qtype,
        "marks": DEFAULT_MARKS[section],
        "language": "en",
        "stem": q["stem"].strip(),
        "options": options or None,
        "years_appeared": years,
        "source": f"{src.key} p{page}",
        "needs_review": bool(q.get("needs_figure")),
    }
    if book:
        rec["verified_new_syllabus"] = True
    return rec


def _append(prev: dict, text: str) -> None:
    text = text.strip()
    if text:
        prev["stem"] = f"{prev['stem'].rstrip()} {text}"


def past_paper(src: Source, total_pages: int, min_year: int) -> AssembleReport:
    rep = AssembleReport()
    subject = chapter = title = section = None
    last: dict | None = None  # last record created (any year), for continuations
    last_year = 0
    pending: list[tuple[dict, int]] = []  # (record, year) before the year filter

    prev_page = 0
    for page, data in _pages(src, total_pages, rep):
        if page != prev_page + 1:
            last = None
        prev_page = page
        header = subject_name(data.get("subject_in_header", ""))
        if header and header != subject:
            subject, chapter, title, section, last = header, None, None, None, None
        for item in data.get("items", []):
            kind = item["kind"]
            if kind == "chapter":
                chapter, title, section = item["chapter_number"] or None, item["chapter_title"], None
                last = None
                continue
            if kind == "section":
                section = item["section"] or None
                last = None
                continue
            questions = item.get("questions", [])
            if item.get("continues_previous_page") and last is not None:
                if questions:
                    _append(last, questions[0]["stem"])
                    if questions[0].get("needs_figure"):
                        last["needs_review"] = True
                    questions = questions[1:]
                year = last_year
            else:
                year = item.get("year") or 0
            if not questions:
                continue
            if not subject:
                rep.skipped["no subject"] += len(questions)
                continue
            if not chapter:
                rep.skipped["no chapter"] += len(questions)
                continue
            if not section:
                rep.skipped["no section"] += len(questions)
                continue
            if not year:
                rep.skipped["no year"] += len(questions)
                continue
            last_year = year
            for q in questions:
                last = _record(src, subject, chapter, title, section, q, page, [year], book=False)
                pending.append((last, year))

    for rec, year in pending:
        if year >= min_year:
            rep.records.append(rec)
        else:
            rep.skipped[f"before {min_year}"] += 1
    return rep


def book(src: Source, total_pages: int, chapter_hints: dict[int, int] | None = None) -> AssembleReport:
    """`chapter_hints` (page -> chapter, from the exercise locator) fill in the
    chapter when only exercise pages were transcribed."""
    rep = AssembleReport()
    chapter, title = None, None
    last: dict | None = None
    prev_page = 0
    wanted = set(chapter_hints) if chapter_hints else None
    for page, data in _pages(src, total_pages, rep, wanted):
        if page != prev_page + 1:
            last = None  # never stitch across pages that were not transcribed
        prev_page = page
        hinted = (chapter_hints or {}).get(page)
        if data.get("chapter_number"):
            chapter, title = data["chapter_number"], data.get("chapter_title") or None
            last = None
        elif hinted and hinted != chapter:
            chapter, title = hinted, None
        if data.get("page_kind") != "exercise":
            last = None
            continue
        for item in data.get("items", []):
            if item.get("continues_previous_page") and last is not None:
                _append(last, item["stem"])
                last["needs_review"] = last["needs_review"] or item.get("needs_figure", False)
                if item.get("options") and not last.get("options"):
                    last["options"], last["type"] = item["options"], "mcq"
                continue
            if not chapter:
                rep.skipped["no chapter"] += 1
                continue
            section = SECTION_FOR_BOOK_TYPE[item["type"]]
            last = _record(src, src.subject or "", chapter, title, section, item, page, [], book=True)
            rep.records.append(last)
    return rep
