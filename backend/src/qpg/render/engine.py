"""Render a paper to the review PDF (A4 portrait) and the 2-up print PDF.

Auto-fit: try font sizes from MAX_PT down to MIN_PT and keep the largest one
whose layout fits `target_pages`. Questions are atomic (never split), but no
page break is forced between sections, so Section B starts on Page 1 whenever
there is room. If even MIN_PT overflows, the paper is rendered at MIN_PT on as
many pages as it needs and flagged `overflow`.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from .. import settings
from ..builder import Blueprint
from ..models import Question
from ..normalize import RTL_LANGUAGES
from .impose import impose_2up

settings.ensure_gtk_on_windows()
import weasyprint  # noqa: E402  (needs the DLL path set first on Windows)

HERE = Path(__file__).resolve().parent
FONTS_DIR = HERE / "fonts"

MAX_PT = 11.8
MIN_PT = 10.0
STEP_PT = 0.2
FONT_SIZES = [round(MAX_PT - i * STEP_PT, 1) for i in range(int(round((MAX_PT - MIN_PT) / STEP_PT)) + 1)]

LATIN_LABELS = ["(a)", "(b)", "(c)", "(d)", "(e)", "(f)"]
URDU_LABELS = ["(الف)", "(ب)", "(ج)", "(د)", "(ہ)", "(و)"]

# Header and numbering words per paper language. The institute name stays as written.
LABELS = {
    "en": {"module": "MODULE # {n}", "class": "CLASS {k} {s}", "marks": "Total Marks:", "time": "Total time:",
           "q": "Q.{n}", "classes": {}, "subjects": {}},
    "ur": {"module": "ماڈیول نمبر {n}", "class": "جماعت {k} — {s}", "marks": "کل نمبر:", "time": "کل وقت:",
           "q": "سوال {n}:", "classes": {"IX": "نہم", "X": "دہم", "XI": "یازدہم", "XII": "دوازدہم"},
           "subjects": {"Urdu": "اردو", "Islamiat": "اسلامیات", "PST": "مطالعۂ پاکستان"}},
    "sd": {"module": "ماڊيول نمبر {n}", "class": "ڪلاس {k} — {s}", "marks": "ڪل مارڪون:", "time": "ڪل وقت:",
           "q": "سوال {n}:", "classes": {"IX": "نائين", "X": "ڏهين", "XI": "يارهين", "XII": "ٻارهين"},
           "subjects": {"Sindhi": "سنڌي", "Asaan Sindhi": "آسان سنڌي"}},
}


def header_lines(bp: Blueprint) -> dict:
    t = LABELS.get(bp.language, LABELS["en"])
    h = bp.header
    subject = t["subjects"].get(h.subject, h.subject if bp.language != "en" else h.subject.upper())
    return {
        "module": t["module"].format(n=h.module) if h.module else None,
        "klass": t["class"].format(k=t["classes"].get(h.klass, h.klass), s=subject),
        "marks": f"{t['marks']} {num(h.total_marks)}" if h.total_marks else "",
        "time": f"{t['time']} {h.time}" if h.time else "",
    }


_FONT_STACKS = {
    "en": '"Arimo", "Liberation Sans", Arial, sans-serif',
    "ur": '"Noto Nastaliq Urdu", "Noto Naskh Arabic", serif',
    "sd": '"Noto Naskh Arabic", serif',
    "ar": '"Noto Naskh Arabic", serif',
}

# ^{...} -> superscript, _{...} -> subscript, x^2 -> x², H_2 -> H₂ style markup.
_SUP = re.compile(r"\^\{([^}]*)\}|\^(-?\w)")
_SUB = re.compile(r"_\{([^}]*)\}|_(\w)")


# A couplet is stored on one line with its two halves split by "----" or a tab;
# an optional "(۱)" / "(الف)" label may lead the line.
_ARABIC = re.compile(r"[\u0600-\u06FF]")
_COUPLET = re.compile(r"^(\([^)]{1,4}\)\s*)?(.+?)\s*(?:-{3,}|\t)\s*(.+)$")


def _inline(s: str) -> str:
    s = _SUP.sub(lambda m: f"<sup>{m.group(1) or m.group(2)}</sup>", s)
    return _SUB.sub(lambda m: f"<sub>{m.group(1) or m.group(2)}</sub>", s)


def fmt(text: str | None) -> Markup:
    out: list[str] = []
    for line in html.escape(text or "").split("\n"):
        m = _COUPLET.match(line.strip()) if _ARABIC.search(line) else None  # "----" is a blank in English
        if m:
            label = f'<td class="sher-label">{m.group(1).strip()}</td>' if m.group(1) else ""
            out.append(f'<table class="sher"><tr>{label}<td>{_inline(m.group(2))}</td>'
                       f"<td>{_inline(m.group(3))}</td></tr></table>")
        else:
            out.append(_inline(line) + "<br>")
    html_out = "".join(out)
    return Markup(html_out[:-4] if html_out.endswith("<br>") else html_out)


def num(x: float | int | None) -> str:
    if x is None:
        return ""
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


def option_columns(options: list[dict], compact: bool = False) -> int:
    """Options per row: four short ones side by side, else two, else one each.
    The compact layout (used only when a paper would not fit otherwise) packs more per row."""
    longest = max((len(o["text"]) for o in options), default=0)
    if longest <= (24 if compact else 16):
        return 4
    if longest <= (60 if compact else 38):
        return 2
    return 1


_env = Environment(loader=FileSystemLoader(HERE), autoescape=select_autoescape(["html", "j2"]))
_env.filters.update(fmt=fmt, num=num, option_columns=option_columns)


@dataclass
class RenderResult:
    review_pdf: bytes
    print_pdf: bytes
    font_pt: float
    pages: int
    last_page_fill: float
    overflow: bool
    compact: bool = False  # tighter spacing and wider option rows were needed to fit


def _sections(bp: Blueprint, selection: dict[str, list[str]], questions: dict[str, Question]) -> list[dict]:
    out = []
    for spec in bp.sections:
        qs = []
        for qid in selection.get(spec.code, []):
            q = questions[qid]
            labels = URDU_LABELS if q.language in RTL_LANGUAGES else LATIN_LABELS
            qs.append(
                {
                    "language": q.language,
                    "dir": q.dir,
                    "stem": q.stem,
                    "image": q.image,
                    "parts": q.parts,
                    "marks": spec.marks_each if spec.marks_each is not None else q.marks,
                    "options": [{"label": labels[i], "text": t} for i, t in enumerate(q.options or [])],
                }
            )
        marks = {d["marks"] for d in qs}
        out.append(
            {
                "spec": spec,
                "questions": qs,
                # Per-question marks only when they differ inside the section.
                "show_marks": spec.type != "mcq" and len(marks) > 1,
                "number": "{n}." if spec.type == "mcq" or spec.form == "blank" else LABELS.get(bp.language, LABELS["en"])["q"],
            }
        )
    return out


def to_html(bp: Blueprint, selection: dict[str, list[str]], questions: dict[str, Question], font_pt: float,
            compact: bool = False) -> str:
    lang = bp.language
    return _env.get_template("paper.html.j2").render(
        lang=lang,
        dir="rtl" if lang in RTL_LANGUAGES else "ltr",
        header=bp.header,
        head=header_lines(bp),
        sections=_sections(bp, selection, questions),
        font_pt=font_pt,
        font_stack=_FONT_STACKS.get(lang, _FONT_STACKS["en"]),
        compact=compact,
        line_height=1.24 if compact else 1.32,
        line_height_nastaliq=1.75 if compact else 1.9,
        gap=round((0.18 if compact else 0.32) * font_pt / MAX_PT, 3),
        fonts=FONTS_DIR.as_uri(),
    )


def _last_page_fill(doc: "weasyprint.Document") -> float:
    """Fraction of the last page's content area that is used (0..1)."""
    page_box = doc.pages[-1]._page_box
    top = page_box.content_box_y()
    height = page_box.height or 1
    bottom = top
    for box in page_box.descendants():
        if type(box).__name__ in ("LineBox", "InlineReplacedBox", "BlockReplacedBox"):
            bottom = max(bottom, box.position_y + box.margin_height())
    return max(0.0, min(1.0, (bottom - top) / height))


def _layout(html_str: str) -> "weasyprint.Document":
    return weasyprint.HTML(string=html_str, base_url=str(settings.STORAGE_DIR)).render()


def _fit(target: int, pages_at) -> float | None:
    """Largest size in FONT_SIZES whose layout has at most `target` pages, or None.
    Page count only grows with font size, so binary-search the list (largest first)."""
    if pages_at(FONT_SIZES[0]) <= target:
        return FONT_SIZES[0]
    if pages_at(FONT_SIZES[-1]) > target:
        return None
    lo, hi = 0, len(FONT_SIZES) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if pages_at(FONT_SIZES[mid]) <= target:
            hi = mid
        else:
            lo = mid + 1
    return FONT_SIZES[lo]


def render(bp: Blueprint, selection: dict[str, list[str]], questions: dict[str, Question]) -> RenderResult:
    """Normal layout at the largest size that fits; if even MIN_PT is too long, the
    compact layout (tighter spacing, more options per row); if that is too long too,
    MIN_PT on as many pages as it takes, flagged `overflow`."""
    target = bp.target_pages
    cache: dict[tuple[float, bool], "weasyprint.Document"] = {}

    def doc_at(pt: float, compact: bool = False) -> "weasyprint.Document":
        if (pt, compact) not in cache:
            cache[(pt, compact)] = _layout(to_html(bp, selection, questions, pt, compact))
        return cache[(pt, compact)]

    compact = False
    best = _fit(target, lambda pt: len(doc_at(pt).pages))
    if best is None:
        compact = True
        best = _fit(target, lambda pt: len(doc_at(pt, True).pages))
    overflow = best is None
    pt = MIN_PT if overflow else best
    doc = doc_at(pt, compact)  # type: ignore[arg-type]
    review = doc.write_pdf()
    return RenderResult(
        review_pdf=review,
        print_pdf=impose_2up(review),
        font_pt=pt,  # type: ignore[arg-type]
        pages=len(doc.pages),
        last_page_fill=round(_last_page_fill(doc), 3),
        overflow=overflow,
        compact=compact,
    )
