"""Find the end-of-chapter exercise pages in a book with free local OCR.

Only the top of each page is read (headings live there). The OCR text is cached
in data/ocr/<key>.json, so the rules below can be tuned without re-reading.

Rules:
  - a chapter opener is a page whose top mentions "Chapter" together with the
    opener's usual furniture ("Teaching Periods", "Students will be able to",
    "Learning Outcomes", "Introduction")
  - or the opener's layout: the number and "Unit"/"Chapter" as separate items
    ("1 | Unit | PROBLEM SOLVING", "Chapter | 01 | IDEOLOGY")
  - an exercise starts on a page whose top says "EXERCISE(S)" / "REVIEW QUESTIONS"
    (OCR misreads the banner as "ENERCISE", "FXERCISE": only "ercise" is matched)
  - it continues on the following pages until the next chapter opener, a
    glossary / index / answers / bibliography page, or RUN_AFTER_SIGNAL pages
  - the chapter number comes from the running header ("Chapter 15 | Homeostasis",
    "Unit-15 Molecular Theory") when the book has one, else from counting openers
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import pages as pagemod
from .registry import DATA_DIR, Source

TOP_FRACTION = 0.33
RENDER_HEIGHT_PX = 800
RUN_AFTER_SIGNAL = 3  # pages kept after the last banner / exercise-looking page
THREADS_PER_WORKER = 2
CHUNK = 20  # pages per task; the cache is saved after every finished task

# OCR often runs words together ("MCQSANSWERKEYS"), so no \b word boundaries.
_EXERCISE = re.compile(r"ercises?|review\s*questions|end\s*of\s*(unit|chapter)\s*questions", re.I)
_SUBHEADING = re.compile(
    r"multiple\s*choice\s*questions|short\s*(answer\s*)?questions|long\s*(answer\s*)?questions"
    r"|numerical\s*(questions|problems)|choose\s*the\s*correct|comprehensive\s*questions"
    r"|encircle\s*the\s*correct|respond\s*(?:to\s*)?the\s*following|numericals?\s*:|section\s*\(?\s*[a-d]\s*\)?\s*:"
    r"|[cse]rqs\b|provide\s*short|answer\s*the\s*following|give\s*short\s*answers"
    r"|(?:^|\|)\s*[A-D]\s*[.)]\s*(?:identify|answer|fill|match|choose|encircle|respond|write|tick|give|define)",
    re.I)
# The page just before an exercise: its banner and first MCQs may sit below the OCR'd top.
_LEAD_IN = re.compile(r"summary|concept\s*map|career\s*opportunities|key\s*points", re.I)
LEAD_IN_WINDOW = 3
# MCQ option labels: "(a)", or "a)" / "a." starting an OCR item (lower case: "A." is a section).
_OPTION = re.compile(r"\(\s*[a-dA-D]\s*\)|(?:^|\|)\s*[a-d]\s*[.)]")
# An item number: "(iv)", "viii)", "iV.", or "4." / "12)" at the start of an OCR item.
_ITEM = re.compile(r"\(\s*(?:i{1,3}|iv|vi{0,3}|ix|xi{0,3}|xiv|xv)\s*\)"
                   r"|(?:^|\|)\s*(?:i{1,3}|iv|vi{0,3}|ix|xi{0,3}|xiv|xv)\s*[.)]"
                   r"|(?:^|\|)\s*\d{1,2}\s*[.)]\s*[A-Za-z]", re.I)
_NOT_EXERCISE = re.compile(r"example|fig\s*\.?\s*\d|activity|solution|step\s*\d", re.I)
_OPENER_FURNITURE = re.compile(
    # "Teaching Periods" is often misread ("TeaebiugPeriods"), so only "periods".
    r"periods|students\s*will\s*be\s*able|learning\s*out|slos\b|introduction|major\s*concept"
    r"|you\s*will\s*learn", re.I)
_OPENER_LAYOUT = re.compile(
    r"(?:^|\|)\s*(?:(\d{1,2})\s*\|\s*(?:unit|chapter)|(?:unit|chapter)\s*\|\s*(\d{1,2}))\s*(?:\||$)", re.I)
# Running header: "Chapter 15", "Chapterl", "Unit-I5", "Unit I:Physics" (OCR reads 1 as l or I).
_HEADER = re.compile(r"(?:chapter|unit)\s*[-:.]?\s*([0-9lIO]{1,2})(?![0-9a-z])", re.I)
_DIGITS = str.maketrans("lIiOo", "11100")
MAX_CHAPTER = 40
_CHAPTER = re.compile(r"\b(chapter|unit)\b", re.I)
_BACK_MATTER = re.compile(r"glossary|index|bibliography|answers?\s*keys?|answers?\s*to\s*(?:exercises|mcqs|problems|numericals|self)|appendix|references", re.I)
# Book-end sections full of "Exercise 1.1" / MCQ-like lines: nothing after them is an
# exercise until the next chapter opener.
_END_MATTER = re.compile(r"^\s*answers?\s*(?:\||$)|answers?\s*keys?|appendix|teach\w*\s*guide", re.I)
_SQUASH = re.compile(r"(?<=[a-z])(?=[A-Z])")  # "MultipleChoiceQuestions" -> "Multiple Choice Questions"


def ocr_cache(src: Source) -> Path:
    return DATA_DIR / "ocr" / f"{src.key}.json"


def _ocr_range(args: tuple[str, list[int]]) -> dict[int, str]:
    pdf, numbers = args
    import numpy as np
    import pypdfium2 as pdfium
    from rapidocr_onnxruntime import RapidOCR

    # Several workers run at once: give each a couple of threads instead of all cores.
    engine = RapidOCR(intra_op_num_threads=THREADS_PER_WORKER, inter_op_num_threads=1, use_cls=False)
    doc = pdfium.PdfDocument(pdf)
    out = {}
    for n in numbers:
        page = doc[n - 1]
        w, h = page.get_size()
        img = page.render(scale=RENDER_HEIGHT_PX / h).to_pil().convert("RGB")
        top = img.crop((0, 0, img.width, int(img.height * TOP_FRACTION)))
        result, _ = engine(np.array(top))
        out[n] = " | ".join(r[1] for r in (result or []))
        page.close()
    doc.close()
    return out


def ocr_tops(src: Source, workers: int = 4, force: bool = False) -> dict[int, str]:
    """OCR the top of every page (cached)."""
    from .pages import page_count

    cache = ocr_cache(src)
    texts: dict[int, str] = {}
    if cache.exists() and not force:
        texts = {int(k): v for k, v in json.loads(cache.read_text(encoding="utf-8")).items()}
    total = page_count(src.pdf)
    todo = [n for n in range(1, total + 1) if n not in texts]
    if todo:
        cache.parent.mkdir(parents=True, exist_ok=True)
        chunks = [todo[i : i + CHUNK] for i in range(0, len(todo), CHUNK)]
        with ProcessPoolExecutor(workers) as pool:
            for part in pool.map(_ocr_range, [(str(src.pdf), c) for c in chunks]):
                texts.update(part)
                cache.write_text(json.dumps({str(k): texts[k] for k in sorted(texts)}, ensure_ascii=False,
                                            indent=0), encoding="utf-8")
    return texts


@dataclass
class ExercisePlan:
    pages: list[int] = field(default_factory=list)
    chapter_of: dict[int, int] = field(default_factory=dict)  # exercise page -> chapter number (opener count)
    openers: list[int] = field(default_factory=list)
    starts: list[int] = field(default_factory=list)
    contents: list[int] = field(default_factory=list)  # the book's table of contents
    probes: list[int] = field(default_factory=list)  # pages whose printed number is read, for the offset

    def as_dict(self) -> dict:
        return {"pages": self.pages, "chapter_of": {str(k): v for k, v in self.chapter_of.items()},
                "openers": self.openers, "starts": self.starts, "contents": self.contents,
                "probes": self.probes}


def _norm(text: str) -> str:
    return _SQUASH.sub(" ", text)


def is_opener(text: str) -> bool:
    t = _norm(text)
    if re.search(r"contents", t, re.I):
        return False
    return bool(_CHAPTER.search(t) and _OPENER_FURNITURE.search(t)) or bool(_OPENER_LAYOUT.search(t))


def _number(raw: str) -> int | None:
    n = int(raw.translate(_DIGITS))
    return n if 1 <= n <= MAX_CHAPTER else None


def opener_number(text: str) -> int | None:
    m = _OPENER_LAYOUT.search(_norm(text))
    return _number(m.group(1) or m.group(2)) if m else None


def header_chapter(text: str) -> int | None:
    """Chapter number from a running header in the first two OCR items."""
    head = " ".join(text.split(" | ")[:2])
    m = _HEADER.search(head)
    return _number(m.group(1)) if m else None


def is_exercise_start(text: str) -> bool:
    return bool(_EXERCISE.search(_norm(text)))


def is_exercise_page(text: str) -> bool:
    """Exercise sub-headings, or a numbered MCQ block, in the top of the page.

    Option letters alone also show up in worked examples and figure labels, so
    an MCQ block needs an item number too ("(iv)", "viii)", "4.") and no
    example/figure."""
    t = _norm(text)
    if _SUBHEADING.search(t):
        return True
    return len(_OPTION.findall(t)) >= 3 and bool(_ITEM.search(t)) and not _NOT_EXERCISE.search(t)


def is_back_matter(text: str) -> bool:
    """A glossary / index / answers heading in the first OCR items, after any
    running header (a heading, not "provide short answers to the following")."""
    return bool(_BACK_MATTER.search(_norm(" | ".join(text.split(" | ")[:3])))) or is_end_matter(text)


def is_end_matter(text: str) -> bool:
    return bool(_END_MATTER.search(_norm(" | ".join(text.split(" | ")[:2]))))


_CONTENTS_HEAD = re.compile(r"contents?\b", re.I)
_TOC_HEAD = re.compile(r"page\s*\|?\s*no|pg\s*\.?\s*#|p\s*\.\s*no", re.I)
_TOC_NUMBER = re.compile(r"^\s*(?:unit|chapter)?\s*[-#]?\s*\d{1,3}(?:\.\d{1,2})?\s*$", re.I)
CONTENTS_SEARCH = 20  # the contents is within the first pages
CONTENTS_MAX = 6


def contents_pages(texts: dict[int, str]) -> list[int]:
    """The table of contents: the first page headed "Contents" (or a "Page No."
    table header), then following pages while they still look like a table
    (several bare page / section numbers). Some books repeat no heading."""
    def is_table(t: str) -> bool:
        return sum(bool(_TOC_NUMBER.match(x)) for x in t.split(" | ")) >= 3

    first = next((n for n in sorted(texts) if n <= CONTENTS_SEARCH and (
        _CONTENTS_HEAD.match(texts[n].strip()) or _TOC_HEAD.search(" | ".join(texts[n].split(" | ")[:6])))), None)
    if first is None:
        return []
    out = [first]
    n = first + 1
    while n in texts and len(out) < CONTENTS_MAX and (is_table(texts[n]) or _CONTENTS_HEAD.match(texts[n].strip())):
        out.append(n)
        n += 1
    return out


def plan(texts: dict[int, str]) -> ExercisePlan:
    """Walk the pages in order. A run of exercise pages starts at an "EXERCISE"
    banner or an exercise-looking page and ends at the next chapter opener, back
    matter, or RUN_AFTER_SIGNAL pages after the last exercise-looking page."""
    p = ExercisePlan()
    chapter = 0
    run_left = 0
    in_end_matter = False
    openers: set[int] = set()

    def add(n: int) -> None:
        if n not in p.chapter_of and n not in openers:
            p.pages.append(n)
            p.chapter_of[n] = chapter

    for n in sorted(texts):
        t = texts[n]
        h = header_chapter(t)
        # A page that repeats the current chapter's number is a body page, even if
        # its top says "Introduction" or "Learning outcomes".
        repeats = h is not None and h == chapter and (opener_number(t) in (None, chapter))
        if h is not None:
            chapter = h
        if is_opener(t) and not repeats:
            chapter = opener_number(t) or header_chapter(t) or chapter + 1
            p.openers.append(n)
            openers.add(n)
            run_left = 0
            in_end_matter = False
            continue
        if is_back_matter(t):
            run_left = 0
            in_end_matter = in_end_matter or is_end_matter(t)
            continue
        if in_end_matter:
            continue
        if is_exercise_start(t):
            p.starts.append(n)
            run_left = RUN_AFTER_SIGNAL
        elif is_exercise_page(t):
            if not run_left:
                # The banner may sit lower on the previous page, below the summary.
                p.starts.append(n)
                if n - 1 in texts:
                    add(n - 1)
            run_left = RUN_AFTER_SIGNAL
        if run_left:
            add(n)
            run_left -= 1
    # Fill the gap between a summary / concept map page and the exercise found after it.
    for s in list(p.starts):
        for m in range(s - 1, s - 1 - LEAD_IN_WINDOW, -1):
            if m in openers or m not in texts:
                break
            if _LEAD_IN.search(_norm(texts[m])):
                for k in range(m + 1, s):
                    if k not in p.chapter_of:
                        p.pages.append(k)
                        p.chapter_of[k] = p.chapter_of.get(s, chapter)
                break
    p.pages.sort()
    p.contents = contents_pages(texts)
    return p


def plan_path(src: Source) -> Path:
    return DATA_DIR / "plans" / f"{src.key}.json"


CONTENTS_SEARCH_PAGES = 12  # language books: where to look for the contents
PROBE_AT = (0.3, 0.5, 0.7)  # language books: where to read printed page numbers


def index_round(total: int) -> ExercisePlan:
    """Urdu / Sindhi books, first round. The OCR here reads only Latin script, so the
    transcriber reads the contents (the first pages, as candidates) and the printed
    number of a few pages; the lesson ranges then give the exercise pages."""
    return ExercisePlan(contents=list(range(1, min(CONTENTS_SEARCH_PAGES, total) + 1)),
                        probes=sorted({max(1, round(total * f)) for f in PROBE_AT}))


LESSON_TAIL = 2  # language books: a lesson's exercise is on its last two printed pages


def printed_to_pdf(samples: list[tuple[int, int]]):
    """Map printed page numbers to PDF pages from (printed, pdf) samples: straight
    lines through them, extended past the ends. Handles a plain offset, a shift
    partway through, and two printed pages per PDF page."""
    pts = sorted({(pr, pdf) for pr, pdf in samples if pr > 0})
    if not pts:
        raise ValueError("no printed page number was read")
    if len(pts) == 1:
        offset = pts[0][1] - pts[0][0]

        def shifted(printed: int) -> int:
            return printed + offset

        shifted.slack = 0  # type: ignore[attr-defined]
        return shifted

    (fx, fy), (lx, ly) = pts[0], pts[-1]
    one_to_one = abs((ly - fy) / (lx - fx) - 1) < 0.15  # else e.g. two printed pages per PDF page

    def to_pdf(printed: int) -> int:
        if one_to_one and printed <= fx:  # beyond the samples: keep the nearest one's offset
            return printed + fy - fx
        if one_to_one and printed >= lx:
            return printed + ly - lx
        i = 0
        while i < len(pts) - 2 and printed > pts[i + 1][0]:
            i += 1
        (x0, y0), (x1, y1) = pts[i], pts[i + 1]
        return round(y0 + (printed - x0) * (y1 - y0) / (x1 - x0))

    # Two printed pages per PDF page: a sample gives only one of the pair, so a
    # mapped page can be one sheet off either way.
    to_pdf.slack = 0 if one_to_one else 1  # type: ignore[attr-defined]
    return to_pdf


def lesson_round(total: int, lessons: list[dict], samples: list[tuple[int, int]],
                 index: ExercisePlan) -> ExercisePlan:
    """Urdu / Sindhi books, second round: the last printed pages of every lesson,
    where its exercise is, each tagged with its lesson number. Keeps the index
    round's pages so they are not asked again."""
    to_pdf = printed_to_pdf(samples)
    slack = to_pdf.slack
    chapter_of: dict[int, int] = {}
    for number, first, last in lesson_ranges(lessons):
        if last is None:  # the last lesson runs to the end of the book
            pages = range(total - LESSON_TAIL + 1, total + 1)
        else:
            pages = range(to_pdf(max(first, last - LESSON_TAIL + 1)) - slack, to_pdf(last) + slack + 1)
        for pg in pages:
            if 1 <= pg <= total:
                chapter_of.setdefault(pg, number)
    return ExercisePlan(pages=sorted(chapter_of), chapter_of=chapter_of,
                        contents=index.contents, probes=index.probes)


def lesson_ranges(lessons: list[dict]) -> list[tuple[int, int, int | None]]:
    """(lesson, first printed page, last printed page or None for the book's last lesson)."""
    starts = sorted((c["start_page"], c["number"]) for c in lessons if c.get("start_page"))
    out = []
    for i, (first, number) in enumerate(starts):
        last = max(starts[i + 1][0] - 1, first) if i + 1 < len(starts) else None
        out.append((number, first, last))
    return out


def fill_round(src: Source, plan: ExercisePlan, lessons: list[dict], samples: list[tuple[int, int]],
               total: int) -> ExercisePlan:
    """After the exercise round comes back: send the rest of every lesson that gave no
    question (its exercise is elsewhere, or it has none), and the page before every
    lesson whose first page sent opens with the rest of a question.
    Pages with a result are kept, so nothing is asked twice."""
    def result(pg: int) -> dict | None:
        path = src.extracted_dir / f"p{pg:04d}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    to_pdf = printed_to_pdf(samples)
    chapter_of = dict(plan.chapter_of)
    for number, first, last in lesson_ranges(lessons):
        mine = sorted(p for p, c in plan.chapter_of.items() if c == number)
        done = [r for r in map(result, mine) if r is not None]
        if len(done) < len(mine):
            continue  # this lesson's round is not back yet
        if not any(r["items"] for r in done):
            end = to_pdf(last) if last is not None else total
            for pg in range(to_pdf(first) - to_pdf.slack, end + to_pdf.slack + 1):
                if 1 <= pg <= total:
                    chapter_of.setdefault(pg, number)
        elif done[0]["items"] and done[0]["items"][0].get("continues_previous_page") and mine[0] > 1:
            chapter_of.setdefault(mine[0] - 1, number)  # the exercise began on the page before
    return ExercisePlan(pages=sorted(chapter_of), chapter_of=chapter_of,
                        contents=plan.contents, probes=plan.probes)


def _samples(src: Source) -> list[tuple[int, int]]:
    """(printed, pdf) page numbers read in the index round."""
    out = []
    for path in sorted(src.extracted_dir.glob("n*.json")):
        printed = json.loads(path.read_text(encoding="utf-8")).get("printed_page_number") or 0
        out.append((printed, int(path.stem[1:])))
    return out


def locate(src: Source, workers: int = 4, force: bool = False) -> ExercisePlan:
    """Plan a book's exercise pages; with its chapter list (config/chapters.yaml)
    the plan is corrected from the contents (chapters.refine)."""
    from . import chapters

    if src.language != "en":
        total = pagemod.page_count(src.pdf)
        p = index_round(total)
        lessons = chapters.load().get(src.klass, {}).get(src.subject or "", [])
        samples = [x for x in _samples(src) if x[0] > 0]
        if lessons and samples:
            p = fill_round(src, lesson_round(total, lessons, samples, p), lessons, samples, total)
    else:
        texts = ocr_tops(src, workers, force)
        p = plan(texts)
        chs = chapters.load().get(src.klass, {}).get(src.subject or "", [])
        if chs:
            chapters.refine(p, chs, texts)
    out = plan_path(src)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(p.as_dict(), indent=1), encoding="utf-8")
    return p


def load_plan(src: Source) -> ExercisePlan | None:
    path = plan_path(src)
    if not path.exists():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    return ExercisePlan(d["pages"], {int(k): v for k, v in d["chapter_of"].items()}, d["openers"], d["starts"],
                        d.get("contents", []), d.get("probes", []))
