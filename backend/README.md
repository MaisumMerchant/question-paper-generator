# qpg backend

The Python service behind the exam paper pipeline: clean question bank, duplicate detection, paper builder, auto-fit two-page renderer, and 2-up print imposition. Every frontend (admin UI, teacher review link, WhatsApp bot) calls the same API.

## Setup (Windows)

1. Install [uv](https://docs.astral.sh/uv/).
2. WeasyPrint needs Pango, which Windows lacks. Install MSYS2 and Pango once:
   ```
   winget install MSYS2.MSYS2
   C:\msys64\usr\bin\bash.exe -lc "pacman -S --noconfirm mingw-w64-ucrt-x86_64-pango"
   ```
   The app finds `C:\msys64\ucrt64\bin` by itself. Set `QPG_GTK_BIN` if it lives elsewhere. Linux needs only `apt install libpango-1.0-0 libpangoft2-1.0-0`.
3. `uv sync`, then `uv run pytest`.

## Commands

```
uv run qpg import questions.json [more.json ...]   # into the bank: cutoff + dedup
uv run qpg build examples/blueprint-xi-physics.yaml [--seed 42]
uv run qpg serve [--reload]                        # API on http://127.0.0.1:8000/docs
```

## Settings (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `QPG_DATABASE_URL` | `sqlite:///backend/qpg.db` | Use a Postgres/Supabase URL in production |
| `QPG_STORAGE_DIR` | `backend/storage` | Rendered PDFs, and question images (`image` paths are relative to it) |
| `QPG_EDITIONS_FILE` | `config/subject_editions.yaml` | New-book cutoff per class and subject |
| `QPG_GTK_BIN` | `C:\msys64\ucrt64\bin` | Pango DLLs on Windows |

## How it works

**Import** (`ingest.py`). Records in the format of [examples/questions-format.json](examples/questions-format.json) are validated, then:

1. **Edition cutoff** (`editions.py`, `config/subject_editions.yaml`). A question is `approved` if it appeared in an exam in the cutoff year or later (2023 by default, 2022 per subject where set), its book edition is new enough, or it is marked `verified_new_syllabus`. Anything else is stored as `quarantined` and never used. A quarantined question is promoted automatically if it shows up again in a newer paper.
2. **Dedup** (`dedup.py`), compared within the same class, subject, language and type:

   | Match | Rule | Result |
   |---|---|---|
   | exact | normalized text identical | not stored; `years_appeared` merged into the existing row |
   | near-exact | similarity ≥ 0.97 (typo, OCR noise) | same as exact |
   | template | identical once numbers are masked | stored in the same cluster |
   | loose | similarity ≥ 0.85 | stored in the same cluster |
   | distinct | below 0.85 | stored as its own cluster |

   Normalization unifies Arabic and Urdu letter forms (yeh, kaf, heh), strips diacritics, and converts Urdu digits. Similarity is a TF-IDF cosine over character n-grams with IDF from the pool, so shared exam boilerplate ("with the help of a neat labelled diagram") does not make different questions look alike. The thresholds sit above the blueprint's 0.78 / 0.90 because n-grams score same-frame questions higher than semantic embeddings would. A multilingual embedding backend (pgvector) can replace the n-grams later under the same rules.

**Build** (`builder.py`). A blueprint ([example](examples/blueprint-xi-physics.yaml)) lists sections by type, count and chapters. The builder takes only approved questions, at most one per cluster in the whole paper, visits chapters round-robin, and favours questions seen in more and more recent exams. The seed makes it reproducible. `swap` replaces one question, preferring the same chapter and an unused cluster.

**Render** (`render/`). One locked template: centered underlined header, Total Marks left and Total time right, no rules, no name box, no footers. Questions never split across pages, and nothing forces Section B onto page 2. The engine binary-searches font sizes from 11.8pt down to 10pt for the largest that fits `target_pages`. If 10pt still overflows, the paper is rendered at 10pt on more pages and flagged `overflow`. Fonts are bundled: Arimo (English), Noto Nastaliq Urdu, Noto Naskh Arabic (Sindhi, Arabic). Markup in question text: `x^2`, `x^{-1}`, `H_2O`, `H_{2}SO_{4}`.

**Print** (`render/impose.py`). Each A4 page becomes an A4 landscape sheet with the page twice, side by side: `[P1 | P1]`, `[P2 | P2]`. Cut down the middle.

Every render is a new `PaperVersion`, with both PDFs stored under `storage/papers/<class>/`.

## API

| Method | Path | |
|---|---|---|
| POST | `/questions/import` | list of question records → import report |
| GET | `/questions` | filter by `klass`, `subject`, `chapter`, `status` |
| GET | `/questions/stats` | counts per class / subject / type / status |
| PATCH | `/questions/{id}` | typo fix (`stem`, `options`, `status`) |
| POST | `/papers` | `{blueprint, seed?}` → build + render |
| GET | `/papers/{id}` | latest version, fit details, selection |
| POST | `/papers/{id}/swap` | `{question_id}` → new version |
| POST | `/papers/{id}/render` | re-render (after a typo fix) |
| POST | `/papers/{id}/approve` | lock the paper |
| GET | `/papers/{id}/review.pdf`, `/papers/{id}/print.pdf` | latest PDFs |

## Getting questions in (`qpg sources`)

Sources are listed in [config/sources.yaml](config/sources.yaml): the four chapter-wise 10-year past-paper compilations (Google Drive) and the English-medium STBB books (`ebooks.stbb.edu.pk`). All of them are scans, so a vision model reads each page into structured JSON: either an outside tool such as Google Antigravity (handoff), or the Claude API.

**With an outside tool (Antigravity):**

```
uv run qpg sources download                 # PDFs into data/raw/ (books are ~200 MB each)
uv run qpg sources locate book-             # books: find exercise pages with free local OCR
uv run qpg sources handoff past- book-      # page images + data/handoff/INSTRUCTIONS.md
#   in Antigravity: "Follow backend/data/handoff/INSTRUCTIONS.md for past-XI pages 1-5"
uv run qpg sources validate                 # check the JSON files it wrote
uv run qpg sources chapters --list          # chapter list per class/subject -> config/chapters.yaml
uv run qpg sources assemble --import        # build records, then import (cutoff + dedup)
```

The tool writes one file per page to `data/extracted/<key>/pNNNN.json`, in the same schema the Claude extractor uses. Books also hand over their table of contents (`cNNNN.jpg` -> `cNNNN.json`); `chapters` merges those into [config/chapters.yaml](config/chapters.yaml), and `assemble` fills missing chapter titles from it. Re-running `handoff` leaves out pages that already have a valid result.

**Exercise pages** (`locate`): the top third of every book page is OCR'd locally (RapidOCR, cached in `data/ocr/`). A run of exercise pages starts at an "EXERCISE" banner, an exercise sub-heading ("Short Questions", "Numerical Questions"…) or a numbered MCQ block, and ends at the next chapter opener, back matter (answer keys, appendix, glossary) or 3 pages after the last exercise signal; the pages between a summary / concept map and the exercise are kept too. The chapter number comes from the running header ("Chapter 15", "Unit-15") or, failing that, from counting chapter openers. The OCR misreads headings ("ENERCISE"), so the rules are loose on purpose. Across the 25 books this keeps 1,568 of about 6,600 pages, roughly one exercise per chapter (Maths and English have many more).

**With the Claude API:**

```
uv run qpg sources download                 # PDFs into data/raw/ (books are ~200 MB each)
uv run qpg sources extract past-XI --pages 1-5   # pilot: direct calls, prints tokens and $/page
uv run qpg sources batch past- book-        # everything else via the Batches API (half price)
uv run qpg sources collect                  # save results once batches end (usually < 1 hour)
uv run qpg sources assemble --import        # build records, then import (cutoff + dedup)
uv run qpg sources status                   # pages and extraction progress
```

Needs Anthropic credentials: `ant auth login`, or set `ANTHROPIC_API_KEY`.

- **Past papers**: every table row becomes one question per sub-question or "OR" alternative, with its year. Subject (running header), chapter and section headings carry forward across pages, and a row cut off at a page break is stitched back together. Only rows from `min_year` (2022) onward are kept.
- **Books**: only the end-of-chapter exercises. MCQs go to section A, short and numerical questions to B, long questions to C. They count as new-syllabus and skip the year cutoff.
- Questions that depend on a figure are imported as `flagged` and stay out of papers until an image is attached.
- Marks are placeholders (A 1, B 4, C 10); blueprints set the printed marks.
- Results per page are kept in `data/extracted/`, so reruns only pay for missing pages. `data/` is not committed.

STBB's e-book portal shows no edition year, so the cutoff years in `subject_editions.yaml` are policy, not scraped.

## Not built yet

- Postgres + pgvector embeddings, Drive/R2 archiving, teacher review links (Phase 2), WhatsApp bot (Phase 3).
