"""Put past-paper questions of the language subjects (Urdu, Islamiat, Sindhi) on
their book lesson.

The 10-year compilations list these subjects by question type, not by lesson,
so their questions arrive without a chapter. Each one is placed:

1. on the lesson whose title it names (a lesson title, or the poet a ghazal
   lesson is named after, e.g. "(میر تقی میر: غزل)");
2. else on the lesson of the most similar book question or lesson title, if the
   similarity is at least MIN_SCORE;
3. else on chapter 0, "General": essays, letters, grammar and couplets from
   outside the book, which every language paper has too.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from ..dedup import Corpus, Fingerprint
from ..normalize import normalize
from .registry import DATA_DIR, Registry

MIN_SCORE = 0.5
MIN_TITLE = 5  # letters; shorter titles ("غزل", "حمد") are too common to name a lesson
GENERAL = 0
GENERAL_TITLE = "General (not from a lesson)"


def _key(text: str) -> str:
    return re.sub(r"\s+", "", normalize(text, "ur"))


@dataclass
class Lesson:
    subject: str
    number: int
    title: str


def _books(registry: Registry, klass: str, subject: str, language: str) -> list:
    """The books a past-paper section can be placed on. Sindhi is examined from
    either Sindhi course, so both are candidates."""
    subjects = {"Sindhi", "Asaan Sindhi"} if subject == "Sindhi" else {subject}
    return [s for s in registry.sources.values()
            if s.kind == "book" and s.klass == klass and s.subject in subjects and s.language == language]


def place(records: list[dict], registry: Registry, table: dict) -> Counter:
    """Fill `chapter` (and maybe `subject`) of language-subject records that have none."""
    out: Counter = Counter()
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in records:
        if r.get("chapter") is None:
            groups[(r["class"], r["subject"], r["language"])].append(r)
    for (klass, subject, language), recs in groups.items():
        books = _books(registry, klass, subject, language)
        docs: list[tuple[Lesson, Fingerprint]] = []
        titles: list[tuple[str, Lesson]] = []
        for b in books:
            for c in table.get(klass, {}).get(b.subject, []):
                lesson = Lesson(b.subject, c["number"], c["title"])
                docs.append((lesson, Fingerprint.of(" ".join([c["title"], *c.get("topics", [])]), language)))
                key = _key(c["title"])
                if len(key) >= MIN_TITLE:
                    titles.append((key, lesson))
            path = DATA_DIR / "records" / f"{b.key}.json"
            if path.exists():
                lessons = {(b.subject, c["number"]): Lesson(b.subject, c["number"], c["title"])
                           for c in table.get(klass, {}).get(b.subject, [])}
                for br in json.loads(path.read_text(encoding="utf-8")):
                    lesson = lessons.get((b.subject, br["chapter"]))
                    if lesson:
                        docs.append((lesson, Fingerprint.of(br["stem"], language)))
        corpus = Corpus()
        for _, fp in docs:
            corpus.add(fp)
        titles.sort(key=lambda t: -len(t[0]))  # the longest title named wins

        placed_subjects: Counter = Counter()
        general = []
        for r in recs:
            text = _key(r["stem"])
            lesson = next((ls for key, ls in titles if key in text), None)
            if lesson is None and docs:
                fp = Fingerprint.of(r["stem"], language)
                score, best = max(((corpus.cosine(fp.grams, d.grams), ls) for ls, d in docs),
                                  key=lambda x: x[0])
                lesson = best if score >= MIN_SCORE else None
            if lesson is None:
                general.append(r)
                continue
            r["subject"], r["chapter"], r["chapter_title"] = lesson.subject, lesson.number, lesson.title
            placed_subjects[lesson.subject] += 1
            out["placed"] += 1
        # General questions go to the course most of the section's placed questions came from.
        course = placed_subjects.most_common(1)[0][0] if placed_subjects else subject
        for r in general:
            r["subject"], r["chapter"], r["chapter_title"] = course, GENERAL, GENERAL_TITLE
            out["general"] += 1
    return out
