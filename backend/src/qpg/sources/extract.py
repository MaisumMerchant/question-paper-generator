"""Read scanned pages with Claude vision and save structured JSON per page.

Two modes:
  run_pages()    direct calls, for a pilot on a few pages (prints usage and cost)
  submit_batch() Message Batches API, half price, for whole sources;
                 collect_batch() writes the results when the batch has ended

Each page is extracted on its own; context that spans pages (subject, chapter,
section, a question cut off at the bottom of a page) is resolved later by
assemble.py, which reads the pages in order.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request

from . import pages as pagemod
from .registry import DATA_DIR, Source

MODEL = "claude-opus-5-5"
EFFORT = "medium"
MAX_TOKENS = 16000
# $ per million tokens (claude-opus-5-5); batches are billed at half.
PRICE_IN, PRICE_OUT = 4.00, 20.00

BATCHES_FILE = DATA_DIR / "batches.json"
MAX_BATCH_BYTES = 200 * 1024 * 1024  # API limit is 256 MB per batch

MARKUP_RULES = """\
Transcription rules:
- Copy wording exactly. Fix only obvious scan noise (stray marks, the diagonal watermark text).
- Superscripts as ^{...} and subscripts as _{...}: H_{2}SO_{4}, 6.02 × 10^{23}, dm^{3}, Ca^{2+}, K_{c}.
- Use Unicode symbols: →, ⇌, ×, °, ±, √, π, Δ, λ, Ω, μ.
- Drop the printed question numbering (e.g. "2. iv)", "(vii)", "Q.3 b)"). Keep sub-part labels inside a
  question, such as (a), (b) or bullet points, each on its own line using \\n.
- MCQ options go in `options` without their (a)/(b) labels; leave `options` empty otherwise.
- Set needs_figure when the question depends on a diagram, graph, table or circuit that is not text.
- Never invent or complete text you cannot read; transcribe what is visible."""

PAST_PAPER_SYSTEM = f"""\
You transcribe pages of a scanned Pakistani board-exam compilation ("10 year questions distribution
according to the chapters") into structured JSON. The pages are tables: a heading row per chapter
("Chapter 2: ATOMIC STRUCTURE"), a heading row per section ("Section B", "Section C", "MCQs"), then one
row per exam year with the question text on the left and the year on the right.

Return the page's rows top to bottom as `items`:
- kind "chapter": a chapter heading row. Fill chapter_number and chapter_title.
- kind "section": a section heading row. Fill section with "A" (MCQs / Section A), "B" or "C".
- kind "entry": one year row. Fill year (the 4-digit year in the right column) and questions.
  A row can hold several separate questions (e.g. "ii) ... iii) ...") or alternatives joined by "OR":
  make each one its own item in `questions`.
  If the first row on the page has no year cell because it continues a row from the previous page, set
  continues_previous_page true and year 0.
For fields that do not apply to an item, use 0 or "".
subject_in_header: the subject named in the page's running header (e.g. "CHEMISTRY"), or "".

{MARKUP_RULES}"""

BOOK_SYSTEM = f"""\
You read pages of a scanned Sindh Textbook Board textbook and extract the end-of-chapter exercise
questions into structured JSON.

page_kind:
- "chapter_start" when the page opens a chapter (shows the chapter number and title).
- "exercise" when the page is part of the end-of-chapter EXERCISE section.
- "other" for everything else (theory, worked examples, in-text self-assessment boxes, summaries,
  answer keys, glossary, contents). Return no items for "other" pages.
chapter_number / chapter_title: fill them when the page shows a chapter heading, else 0 / "".

For "exercise" pages, return every question in `items`, top to bottom:
- type "mcq" for multiple-choice questions (with their options), "short" for short-answer questions,
  "long" for long / descriptive / comprehensive questions, "numerical" for numerical problems.
  Use the exercise's own sub-headings to decide. Fill-in-the-blank and true/false items count as "short".
- continues_previous_page: true only for the first item when it is the rest of a question that began on
  the previous page.
- Skip answers printed in the book.
- needs_figure: also true when the question can only be answered with a reading passage, poem, table or
  diagram that is not part of the question itself (e.g. "Read the passage and answer", "In the poem...").

{MARKUP_RULES}"""

_QUESTION = {
    "type": "object",
    "properties": {
        "stem": {"type": "string"},
        "options": {"type": "array", "items": {"type": "string"}},
        "needs_figure": {"type": "boolean"},
    },
    "required": ["stem", "options", "needs_figure"],
    "additionalProperties": False,
}

PAST_PAPER_SCHEMA = {
    "type": "object",
    "properties": {
        "subject_in_header": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["chapter", "section", "entry"]},
                    "chapter_number": {"type": "integer"},
                    "chapter_title": {"type": "string"},
                    "section": {"type": "string", "enum": ["", "A", "B", "C"]},
                    "year": {"type": "integer"},
                    "continues_previous_page": {"type": "boolean"},
                    "questions": {"type": "array", "items": _QUESTION},
                },
                "required": [
                    "kind", "chapter_number", "chapter_title", "section", "year",
                    "continues_previous_page", "questions",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": ["subject_in_header", "items"],
    "additionalProperties": False,
}

BOOK_SCHEMA = {
    "type": "object",
    "properties": {
        "page_kind": {"type": "string", "enum": ["chapter_start", "exercise", "other"]},
        "chapter_number": {"type": "integer"},
        "chapter_title": {"type": "string"},
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": ["mcq", "short", "long", "numerical"]},
                    "stem": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "needs_figure": {"type": "boolean"},
                    "continues_previous_page": {"type": "boolean"},
                },
                "required": ["type", "stem", "options", "needs_figure", "continues_previous_page"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["page_kind", "chapter_number", "chapter_title", "items"],
    "additionalProperties": False,
}


CONTENTS_SYSTEM = """\
You read the table of contents of a scanned Sindh Textbook Board textbook. A book's contents may span
several pages; you get one page at a time.

- is_contents: false if the page is not part of the table of contents (a preface, a chapter page);
  then return no chapters.
- chapters: every chapter / unit listed on this page, top to bottom, with its number as printed
  (as an integer; 0 if the book does not number it), its title exactly as printed in normal title case
  ("Theories of Covalent Bonding and Shapes of Molecules"), and the printed page number it starts on
  (0 if not shown).
- part: the book's grouping the chapter falls under when it has one, e.g. "Section A: Prose",
  "Section B: Poetry"; else "".
- topics: the sub-entries listed under the chapter on this page ("1.1 Reading Comprehension: Quaid on
  11th August, 1947"), without page numbers; [] if none.
- Do not list the preface, glossary, index, answer keys or appendices as chapters."""

CONTENTS_SCHEMA = {
    "type": "object",
    "properties": {
        "is_contents": {"type": "boolean"},
        "chapters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "number": {"type": "integer"},
                    "title": {"type": "string"},
                    "part": {"type": "string"},
                    "start_page": {"type": "integer"},
                    "topics": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["number", "title", "part", "start_page", "topics"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["is_contents", "chapters"],
    "additionalProperties": False,
}


def _prompt(src: Source) -> tuple[str, dict]:
    return (PAST_PAPER_SYSTEM, PAST_PAPER_SCHEMA) if src.kind == "past_paper" else (BOOK_SYSTEM, BOOK_SCHEMA)


def _params(src: Source, image: Path, page: int) -> dict:
    system, schema = _prompt(src)
    data = base64.standard_b64encode(image.read_bytes()).decode("ascii")
    context = f"Class {src.klass}" + (f", subject {src.subject}" if src.subject else "") + f". Page {page}."
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": system,
        "output_config": {"effort": EFFORT, "format": {"type": "json_schema", "schema": schema}},
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}},
                {"type": "text", "text": context},
            ],
        }],
    }


def result_path(src: Source, page: int) -> Path:
    return src.extracted_dir / f"p{page:04d}.json"


def _save(src: Source, page: int, message) -> dict:
    """Validate and store one page result. Raises on refusal / truncation / bad JSON."""
    if message.stop_reason == "refusal":
        raise RuntimeError(f"page {page}: refused ({getattr(message.stop_details, 'category', None)})")
    if message.stop_reason == "max_tokens":
        raise RuntimeError(f"page {page}: output hit max_tokens")
    text = next(b.text for b in message.content if b.type == "text")
    data = json.loads(text)
    data["_page"] = page
    data["_usage"] = {"input": message.usage.input_tokens, "output": message.usage.output_tokens}
    out = result_path(src, page)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


@dataclass
class Usage:
    pages: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    errors: list[str] = field(default_factory=list)

    def cost(self, batch: bool = False) -> float:
        c = (self.input_tokens * PRICE_IN + self.output_tokens * PRICE_OUT) / 1e6
        return c / 2 if batch else c

    def summary(self) -> str:
        if not self.pages:
            return "no pages extracted"
        per = self.cost() / self.pages
        return (f"{self.pages} page(s): {self.input_tokens:,} input + {self.output_tokens:,} output tokens, "
                f"${self.cost():.3f} (${per:.4f}/page; batch price ${per / 2:.4f}/page)")


def _todo(src: Source, numbers: list[int], force: bool) -> list[int]:
    return [n for n in numbers if force or not result_path(src, n).exists()]


def run_pages(src: Source, numbers: list[int], force: bool = False, client: anthropic.Anthropic | None = None) -> Usage:
    """Extract pages now, one request each (full price). For pilots and small reruns."""
    client = client or anthropic.Anthropic()
    images = pagemod.render(src.pdf, src.pages_dir, numbers)
    usage = Usage()
    for n, image in zip(numbers, images):
        if not _todo(src, [n], force):
            continue
        try:
            # Refusal fallback: if Opus 5.5 declines a page, the API retries it on
            # a fallback model within the same call (not available in batches).
            msg = client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **_params(src, image, n)
            )
            _save(src, n, msg)
            usage.pages += 1
            usage.input_tokens += msg.usage.input_tokens
            usage.output_tokens += msg.usage.output_tokens
            print(f"  {src.key} p{n}: ok", flush=True)
        except (anthropic.APIStatusError, anthropic.APIConnectionError, RuntimeError, json.JSONDecodeError) as e:
            usage.errors.append(f"{src.key} p{n}: {e}")
            print(f"  {src.key} p{n}: ERROR {e}", flush=True)
    return usage


def _load_batches() -> dict:
    return json.loads(BATCHES_FILE.read_text(encoding="utf-8")) if BATCHES_FILE.exists() else {}


def _store_batches(data: dict) -> None:
    BATCHES_FILE.parent.mkdir(parents=True, exist_ok=True)
    BATCHES_FILE.write_text(json.dumps(data, indent=1), encoding="utf-8")


def submit_batch(sources: list[tuple[Source, list[int]]], force: bool = False,
                 client: anthropic.Anthropic | None = None) -> list[str]:
    """Queue every not-yet-extracted page; splits into several batches by size."""
    client = client or anthropic.Anthropic()
    requests: list[tuple[int, Request]] = []
    for src, numbers in sources:
        todo = _todo(src, numbers, force)
        for n, image in zip(todo, pagemod.render(src.pdf, src.pages_dir, todo)):
            params = _params(src, image, n)
            requests.append((image.stat().st_size, Request(
                custom_id=f"{src.key}__p{n:04d}", params=MessageCreateParamsNonStreaming(**params))))

    ids, chunk, size = [], [], 0
    record = _load_batches()

    def flush() -> None:
        nonlocal chunk, size
        if chunk:
            batch = client.messages.batches.create(requests=chunk)
            ids.append(batch.id)
            record[batch.id] = {"status": "submitted", "requests": len(chunk)}
            _store_batches(record)
            print(f"submitted {batch.id}: {len(chunk)} pages", flush=True)
        chunk, size = [], 0

    for nbytes, req in requests:
        est = nbytes * 4 // 3 + 20_000  # base64 + prompt
        if size + est > MAX_BATCH_BYTES:
            flush()
        chunk.append(req)
        size += est
    flush()
    return ids


def collect_batch(batch_id: str, sources: dict[str, Source], client: anthropic.Anthropic | None = None) -> Usage:
    """Write the results of an ended batch. Returns usage; raises if not ended yet."""
    client = client or anthropic.Anthropic()
    batch = client.messages.batches.retrieve(batch_id)
    if batch.processing_status != "ended":
        c = batch.request_counts
        raise RuntimeError(f"{batch_id} is {batch.processing_status}: {c.processing} processing, {c.succeeded} done")
    usage = Usage()
    for res in client.messages.batches.results(batch_id):
        key, _, p = res.custom_id.partition("__p")
        src, page = sources[key], int(p)
        if res.result.type != "succeeded":
            detail = getattr(getattr(res.result, "error", None), "error", None)
            usage.errors.append(f"{res.custom_id}: {res.result.type} {detail or ''}".strip())
            continue
        try:
            msg = res.result.message
            _save(src, page, msg)
            usage.pages += 1
            usage.input_tokens += msg.usage.input_tokens
            usage.output_tokens += msg.usage.output_tokens
        except (RuntimeError, json.JSONDecodeError) as e:
            usage.errors.append(f"{res.custom_id}: {e}")
    record = _load_batches()
    record[batch_id] = {**record.get(batch_id, {}), "status": "collected", "pages": usage.pages,
                        "errors": len(usage.errors), "cost_usd": round(usage.cost(batch=True), 2)}
    _store_batches(record)
    return usage
