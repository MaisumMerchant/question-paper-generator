"""What the vision tool is told: the transcription prompts and the JSON format
of one page's result (past paper, book exercise page, book contents page).

handoff.py writes these into data/handoff/INSTRUCTIONS.md; assemble.py and
chapters.py read the results. Each page is transcribed on its own; context that
spans pages (subject, chapter, section, a question cut off at the bottom of a
page) is resolved by assemble.py, which reads the pages in order.
"""

MARKUP_RULES = """\
Transcription rules:
- Copy wording exactly. Fix only obvious scan noise (stray marks, the diagonal watermark text).
- Superscripts as ^{...} and subscripts as _{...}: H_{2}SO_{4}, 6.02 × 10^{23}, dm^{3}, Ca^{2+}, K_{c}.
- Use Unicode symbols: →, ⇌, ×, °, ±, √, π, Δ, λ, Ω, μ.
- Drop the printed question numbering (e.g. "2. iv)", "(vii)", "Q.3 b)"). Keep sub-part labels inside a
  question, such as (a), (b) or bullet points, each on its own line using \\n.
- MCQ options go in `options` without their (a)/(b) labels; leave `options` empty otherwise.
- Set needs_figure when the question depends on a diagram, graph, table or circuit that is not text.
- Urdu, Sindhi and Arabic text stays in its own script, copied exactly; keep the diacritics (aerab) of
  Quran verses and Hadith. Integer fields (chapter, lesson and page numbers) are plain integers even when
  the page prints Urdu or Arabic digits.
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
Urdu and Sindhi language books (and Islamiyat in Urdu): each lesson (سبق) or poem is a chapter, numbered as
the book's contents number it; its exercise is the questions after the text (headed e.g. مشق، سوالات،
مشقي سوال). The lesson's own prose, poem or Quran text is "other", not a question. Leave out classroom
activities (سرگرمی / سرگرمیاں / سرگرمي): tasks done in class, in groups, on a chart, from the library or online.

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
  ("Theories of Covalent Bonding and Shapes of Molecules"; Urdu and Sindhi titles in their own script), and the printed page number it starts on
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


PAGE_NUMBER_SYSTEM = """\
You read one page of a scanned textbook and report the page number printed on it (usually in a
corner at the top or bottom; it may be in Urdu or Arabic digits). Return it as a plain integer, or 0
if no page number is printed."""

PAGE_NUMBER_SCHEMA = {
    "type": "object",
    "properties": {"printed_page_number": {"type": "integer"}},
    "required": ["printed_page_number"],
    "additionalProperties": False,
}
