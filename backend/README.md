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
uv run qpg serve [--reload]                        # prints the admin dashboard address with its key
uv run qpg serve --tunnel                          # same, reachable from phones through a Cloudflare quick tunnel
```

## Settings (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `QPG_DATABASE_URL` | `sqlite:///backend/qpg.db` | Use a Postgres/Supabase URL in production |
| `QPG_STORAGE_DIR` | `backend/storage` | Rendered PDFs, and question images (`image` paths are relative to it) |
| `QPG_EDITIONS_FILE` | `config/subject_editions.yaml` | New-book cutoff year (per subject if needed) |
| `QPG_PRESETS_FILE` | `config/paper_presets.yaml` | Sections the dashboard fills in per subject (read on every request: edit and reload) |
| `QPG_GTK_BIN` | `C:\msys64\ucrt64\bin` | Pango DLLs on Windows |
| `QPG_PUBLIC_URL` | `http://127.0.0.1:8000` | Address teachers open; review links are built on it |
| `QPG_ARCHIVE_DIR` | `storage/approved` | Approved papers' final PDFs, in class folders |
| `QPG_ADMIN_KEY` | generated in `storage/admin-key.txt` | Unlocks the dashboard and admin API |
| `QPG_SECRET` | generated in `storage/link-secret.txt` | Signs review links; changing it invalidates every link |

## How it works

**Import** (`ingest.py`). Records in the format of [examples/questions-format.json](examples/questions-format.json) are validated, then:

1. **Edition cutoff** (`editions.py`, `config/subject_editions.yaml`). A question is `approved` if it appeared in an exam in the cutoff year or later (2022; a subject can be raised to 2023) or comes from a current STBB book (`verified_new_syllabus`). Anything else is stored as `quarantined` and never used. A quarantined question is promoted automatically if it shows up again in a newer paper.
2. **Dedup** (`dedup.py`), compared within the same class, subject, language and type:

   | Match | Rule | Result |
   |---|---|---|
   | exact | normalized text identical | not stored; `years_appeared` merged into the existing row |
   | near-exact | similarity ≥ 0.97 (typo, OCR noise) | same as exact |
   | template | identical once numbers are masked | stored in the same cluster |
   | loose | similarity ≥ 0.85 | stored in the same cluster |
   | distinct | below 0.85 | stored as its own cluster |

   Normalization unifies Arabic and Urdu letter forms (yeh, kaf, heh), strips diacritics, and converts Urdu digits. Similarity is a TF-IDF cosine over character n-grams with IDF from the pool, so shared exam boilerplate ("with the help of a neat labelled diagram") does not make different questions look alike. The thresholds sit above the blueprint's 0.78 / 0.90 because n-grams score same-frame questions higher than semantic embeddings would. A multilingual embedding backend (pgvector) can replace the n-grams later under the same rules.

**Build** (`builder.py`). A blueprint ([example](examples/blueprint-xi-physics.yaml)) lists sections by type, count and chapters. The builder takes only approved questions, at most one per cluster in the whole paper, visits chapters round-robin, and favours questions seen in more and more recent exams. The seed makes it reproducible. A section can also set `form` (`question`: no fill-in-the-blanks, `blank`: only those, `any`) and `max_chars` (leave out longer items, e.g. whole cloze passages). `swap` replaces one question, preferring the same chapter and an unused cluster.

**Render** (`render/`). One locked template: centered underlined header, Total Marks left and Total time right, no rules, no name box, no footers. Questions never split across pages, and nothing forces Section B onto page 2. The engine binary-searches font sizes from 11.8pt down to 10pt for the largest that fits `target_pages`. If 10pt still overflows, a compact layout (tighter line spacing, more MCQ options per row) is tried; only if that overflows too is the paper rendered on more pages and flagged `overflow`. The build adds a note when the last page is under 65% full at 11.8pt, or the paper fits on fewer pages than asked. Urdu and Sindhi papers print their header, totals, question numbers (سوال 1:) and options (الف/ب/ج/د) in their own language; a couplet (two halves split by `---` or a tab) prints as a centred two-column line. Fonts are bundled: Arimo (English), Noto Nastaliq Urdu, Noto Naskh Arabic (Sindhi, Arabic). Markup in question text: `x^2`, `x^{-1}`, `H_2O`, `H_{2}SO_{4}`.

**Print** (`render/impose.py`). Each A4 page becomes an A4 landscape sheet with the page twice, side by side: `[P1 | P1]`, `[P2 | P2]`. Cut down the middle.

Every render is a new `PaperVersion`, with both PDFs stored under `storage/papers/<class>/`.

## Dashboard and review links

- `/admin` is the dashboard. Open the address `qpg serve` prints once; the key is then kept in a cookie.
  - **Build:** pick class, subject, module and chapters; the sections are filled in from `config/paper_presets.yaml` (by "<class> <subject>", "<subject> (<language>)", "<subject>", then "default") and can be changed, added or removed. A section takes questions from the ticked chapters, from chapter 0 "General" (essays, letters, unplaced past-paper questions) or from every chapter.
  - **Papers:** each paper's pages, PDFs and history. Create a review link per teacher, then "Send on WhatsApp" opens WhatsApp with the message ready.
  - **Flagged:** approve, edit, attach a figure or reject questions held out of papers; filter by class and subject (with counts).
  - The top line shows the address review links use, and warns while the tunnel is down.
- `/r/<link>` is a teacher's page: no login, made for phones.
  - It shows the paper's pages as images.
  - Per question: swap (choose from same-chapter questions that duplicate nothing in the paper, or "pick one for me"), fix a typo, write their own question, or add a photo. Then approve.
- Every change re-renders both PDFs as a new version, noted with who made it. Text, status and figure edits to bank questions are logged in `question_edits`.
  - Typo fixes keep the question's original hashes, so re-importing the source merges into the fixed row instead of bringing the typo back.
- Approval locks the paper and copies its final PDFs to `QPG_ARCHIVE_DIR/<class>/`.
- A link is signed and can be revoked. It can't reach anything but its own paper.
- Teachers reach this PC through `qpg serve --tunnel`. It needs `cloudflared` (`winget install Cloudflare.cloudflared`) but no Cloudflare account.
  - Links work only while the server runs.
  - The address changes on every start. The server doesn't wait for the tunnel: it is requested in the background, retried (10s, doubling to 60s) and restarted if cloudflared exits. Links are signed independently of the address, so the Papers tab's WhatsApp button re-sends the same link at the new address.
  - We request the quick tunnel from `api.trycloudflare.com` ourselves and run `cloudflared tunnel run` with it, because cloudflared's own request timed out on this network. The tunnel's credentials go to `storage/tunnel-credentials.json`.
  - A fixed address needs a named tunnel: a Cloudflare account and a domain.

## API

Admin routes need the `X-Admin-Key` header, or the dashboard's cookie.

| Method | Path | |
|---|---|---|
| POST | `/questions/import` | list of question records → import report |
| GET | `/questions` | filter by `klass`, `subject`, `language`, `chapter`, `status`; `limit`, `offset` → `{total, items}` |
| GET | `/questions/stats` | counts per class / subject / type / status |
| GET | `/presets` | the section presets from `QPG_PRESETS_FILE` |
| GET | `/status` | `{public_url, local_only}`: the address review links use |
| GET | `/catalog` | class → subject → language and chapters with approved counts per type (a subject in two languages is listed as e.g. "PST (Urdu)") |
| PATCH | `/questions/{id}` | fix `stem` / `options`, set `status` (approved, flagged, rejected) |
| POST | `/questions/{id}/image` | attach a figure (multipart `file`) |
| GET, POST | `/papers` | list; `{blueprint, seed?}` → build + render |
| GET | `/papers/{id}` | versions, fit details, sections with question text |
| GET | `/papers/{id}/candidates/{qid}` | possible replacements, same chapter first |
| POST | `/papers/{id}/swap` | `{question_id, replacement_id?}` → new version |
| POST | `/papers/{id}/edit`, `/own`, `/image` | fix a question, put in your own, attach a figure → new version |
| POST | `/papers/{id}/render`, `/approve` | re-render; lock and archive |
| GET | `/papers/{id}/review.pdf`, `/print.pdf`, `/pages/{n}.png` | latest PDFs and page images |
| GET, POST | `/papers/{id}/links` | review links; `{teacher}` → link with its WhatsApp share URL |
| DELETE | `/links/{id}` | revoke a link |

A review link reaches the same paper actions at `/r/<link>/api` (`/candidates/{qid}`, `/swap`, `/edit`, `/own`, `/image`, `/approve`, PDFs, pages), and nothing else.

## Getting questions in (`qpg sources`)

Sources are listed in [config/sources.yaml](config/sources.yaml): the four chapter-wise 10-year past-paper compilations (Google Drive) and the STBB books (`ebooks.stbb.edu.pk`): English-medium subjects plus the Urdu, Sindhi and Islamiat (Urdu) books. All of them are scans. Page images are handed to an outside vision tool, which returns one JSON result per page: Google Antigravity working in this folder (`handoff`), or any chat tool such as Gemini through zip packs (`pack` / `unpack`).

```
uv run qpg sources download                 # PDFs into data/raw/ (books are ~200 MB each)
uv run qpg sources locate book-             # books: find exercise + contents pages (local OCR)
uv run qpg sources handoff                  # page images + data/handoff/INSTRUCTIONS.md
#   in Antigravity: "Follow backend/data/handoff/INSTRUCTIONS.md for ..."
uv run qpg sources pack --name urdu-index   # or: data/packs/urdu-index/urdu-index-NNN.zip, 40 pages + instructions each
#   in Gemini: upload a pack, "Follow INSTRUCTIONS.md in this zip; return the JSON files as one zip"
uv run qpg sources unpack ~/Downloads/results.zip   # check the returned files and file them
```

Urdu and Sindhi books can't be located by the local OCR, which reads only Latin script. They go in two rounds. The first, index round sends the first 12 pages as contents candidates, plus 3 pages whose printed page number is read (`nNNNN`), giving the offset between printed and PDF pages. The second sends the last pages of each lesson.

```
uv run qpg sources validate                 # check the JSON files it wrote
uv run qpg sources status                   # pages and results per source
uv run qpg sources chapters --list          # chapter list per class/subject -> config/chapters.yaml
uv run qpg sources assemble --import        # build records, then import (cutoff + dedup)
```

Results go to `data/extracted/<key>/pNNNN.json` (and `cNNNN.json` for a book's contents pages), in the formats defined in `sources/prompts.py`. Re-running `handoff` leaves out pages that already have a valid result. `data/` is not committed.

**Exercise pages** (`locate`): the top third of every book page is OCR'd locally (RapidOCR, cached in `data/ocr/`). A run of exercise pages starts at an "EXERCISE" banner, an exercise sub-heading ("Short Questions", "Numerical Questions"…) or a numbered MCQ block, and ends at the next chapter opener, back matter (answer keys, appendix, glossary) or 3 pages after the last exercise signal; the pages between a summary / concept map and the exercise are kept too. The chapter number comes from the running header ("Chapter 15", "Unit-15") or, failing that, from counting chapter openers. The OCR misreads headings ("ENERCISE"), so the rules are loose on purpose. Across the 25 books this keeps 1,568 of about 6,600 pages, roughly one exercise per chapter (Maths and English have many more).

**Chapters** (`chapters`): the books' contents pages are merged into [config/chapters.yaml](config/chapters.yaml). `assemble` checks every question's chapter against it: matching titles take the book's title, English lessons and poems move to the book unit that lists them, and questions whose chapter disagrees with the book (old-syllabus chapters, misnumbering) are flagged for review.

**Assembly** (`assemble`):

- **Past papers**: every table row becomes one question per sub-question or "OR" alternative, with its year. Rows without a year are the compilations' "important questions from new book" blocks; they are kept as new-syllabus questions. Urdu / Sindhi subjects (Urdu, Islamiat, Sindhi, Urdu-medium PST) get their language from the header script, and are put on a book lesson by `place.py` (lesson title in the question, or a close match to its exercise), else on chapter 0, "General (not from a lesson)". Subject (running header), chapter and section headings carry forward across pages, and a row cut off at a page break is stitched back together. Only rows from `min_year` (2022) onward are kept.
- **Books**: only the end-of-chapter exercises. MCQs go to section A, short and numerical questions to B, long questions to C. They count as new-syllabus and skip the year cutoff.
- Questions that depend on a figure, passage or table are imported as `flagged` and stay out of papers until reviewed.
- Marks are placeholders (A 1, B 4, C 10); blueprints set the printed marks.

## Not built yet

- The WhatsApp bot (Phase 3), and a fixed address for review links (needs a Cloudflare account and a domain). Known issues are listed in [docs/plan.md](../docs/plan.md).
- pgvector embeddings in place of character n-grams (optional).
