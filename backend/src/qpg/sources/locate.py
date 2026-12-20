"""Find the end-of-chapter exercise pages in a book with free local OCR.

Only the top of each page is read (headings live there). The OCR text is cached
in data/ocr/<key>.json, so the rules below can be tuned without re-reading.

Rules:
  - a chapter opener is a page whose top mentions "Chapter" together with the
    opener's usual furniture ("Teaching Periods", "Students will be able to",
    "Learning Outcomes", "Introduction")
  - an exercise starts on a page whose top says "EXERCISE(S)" / "REVIEW QUESTIONS"
  - it continues on the following pages until the next chapter opener, a
    glossary / index / answers / bibliography page, or MAX_RUN pages
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from .registry import DATA_DIR, Source

TOP_FRACTION = 0.33
RENDER_HEIGHT_PX = 800
RUN_AFTER_SIGNAL = 3  # pages kept after the last banner / exercise-looking page
THREADS_PER_WORKER = 2
CHUNK = 20  # pages per task; the cache is saved after every finished task

# OCR often runs words together ("MCQSANSWERKEYS"), so no \b word boundaries.
_EXERCISE = re.compile(r"exercises?|review\s*questions", re.I)
_SUBHEADING = re.compile(
    r"multiple\s*choice\s*questions|short\s*(answer\s*)?questions|long\s*(answer\s*)?questions"
    r"|numerical\s*(questions|problems)|choose\s*the\s*correct|comprehensive\s*questions", re.I)
_OPTION = re.compile(r"\(\s*[a-d]\s*\)", re.I)
_ROMAN_ITEM = re.compile(r"\(\s*(?:i{1,3}|iv|vi{0,3}|ix|xi{0,3}|xiv|xv)\s*\)", re.I)
_NOT_EXERCISE = re.compile(r"example|fig\s*\.?\s*\d|activity|solution", re.I)
_OPENER_FURNITURE = re.compile(
    r"teaching\s*periods|students\s*will\s*be\s*able|learning\s*outcomes|weightage|introduction", re.I)
_CHAPTER = re.compile(r"\b(chapter|unit)\b", re.I)
_BACK_MATTER = re.compile(r"glossary|index|bibliography|answers?\s*keys?|answers?\s*to|appendix|references", re.I)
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

    def as_dict(self) -> dict:
        return {"pages": self.pages, "chapter_of": {str(k): v for k, v in self.chapter_of.items()},
                "openers": self.openers, "starts": self.starts}


def _norm(text: str) -> str:
    return _SQUASH.sub(" ", text)


def is_opener(text: str) -> bool:
    t = _norm(text)
    return bool(_CHAPTER.search(t) and _OPENER_FURNITURE.search(t))


def is_exercise_start(text: str) -> bool:
    return bool(_EXERCISE.search(_norm(text)))


def is_exercise_page(text: str) -> bool:
    """Exercise sub-headings, or a numbered MCQ block, in the top of the page.

    Option letters alone also show up in worked examples and figure labels, so
    an MCQ block needs a roman-numeral item number too and no example/figure."""
    t = _norm(text)
    if _SUBHEADING.search(t):
        return True
    return len(_OPTION.findall(t)) >= 3 and bool(_ROMAN_ITEM.search(t)) and not _NOT_EXERCISE.search(t)


def is_back_matter(text: str) -> bool:
    return bool(_BACK_MATTER.search(_norm(text)))


def plan(texts: dict[int, str]) -> ExercisePlan:
    """Walk the pages in order. A run of exercise pages starts at an "EXERCISE"
    banner or an exercise-looking page and ends at the next chapter opener, back
    matter, or RUN_AFTER_SIGNAL pages after the last exercise-looking page."""
    p = ExercisePlan()
    chapter = 0
    run_left = 0
    openers: set[int] = set()

    def add(n: int) -> None:
        if n not in p.chapter_of and n not in openers:
            p.pages.append(n)
            p.chapter_of[n] = chapter

    for n in sorted(texts):
        t = texts[n]
        if is_opener(t):
            chapter += 1
            p.openers.append(n)
            openers.add(n)
            run_left = 0
            continue
        if is_back_matter(t):
            run_left = 0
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
    p.pages.sort()
    return p


def plan_path(src: Source) -> Path:
    return DATA_DIR / "plans" / f"{src.key}.json"


def locate(src: Source, workers: int = 4, force: bool = False) -> ExercisePlan:
    p = plan(ocr_tops(src, workers, force))
    out = plan_path(src)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(p.as_dict(), indent=1), encoding="utf-8")
    return p


def load_plan(src: Source) -> ExercisePlan | None:
    path = plan_path(src)
    if not path.exists():
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    return ExercisePlan(d["pages"], {int(k): v for k, v in d["chapter_of"].items()}, d["openers"], d["starts"])
