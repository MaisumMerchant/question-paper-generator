# Build plan

Follows [blueprint.html](blueprint.html) (Exam Paper Pipeline & Architecture Blueprint).

## Phase 1: clean bank and PDF engine (done)

- Question bank for IX–XII, English medium: 10,013 questions, 8,940 approved, 1,137 flagged.
  - Sources: 2022+ past papers and every STBB book exercise.
  - Every question is tagged with its chapter from the book's contents pages.
- Dedup: exact repeats merge their years; same-template and loose variants share a cluster; a paper uses at most one question per cluster.
- Paper builder: chapter round-robin, weighted by how often and how recently a question appeared.
- Renderer: LIFE EDUCATION CENTRE house style, auto-fit 11.8pt → 10pt into the target pages, 2-up [1|1] [2|2] print PDF.
- Differences from the blueprint:
  - SQLite locally. Postgres works through `QPG_DATABASE_URL` when hosted.
  - Character n-gram similarity instead of pgvector embeddings. Same rules; it can be swapped later.

## Phase 2: teacher review links and admin dashboard (built)

Teacher review link (no login, opens in WhatsApp's in-app browser):
- Signed link per paper and teacher. It can be revoked, and it stops editing once the paper is approved.
- Page images of the paper, so phones that can't show PDFs inline still see the exact layout.
- Per question:
  - Swap: pick from same-chapter questions that are not duplicates of anything already in the paper.
  - Fix a typo inline: the fix goes into the bank, so every later paper gets it.
  - Replace with your own text, or attach a photo or diagram.
- Every change re-renders both PDFs as a new version and is logged with the teacher's name. Old versions are kept.
- Approve: locks the paper and copies the final review and 2-up print PDFs into the archive folder, `IX/ X/ XI/ XII/`.

Admin dashboard (for you):
- Build a paper: class, subject, module, chapters, counts and marks per section.
- Papers list: versions, status, PDFs, and "create review link" with a WhatsApp share button.
- Flagged queue: questions waiting for review (missing figure, reading passage, chapter mismatch). Approve, edit, attach a figure, or reject.

Frontend: plain HTML pages served by the FastAPI app instead of a separate Next.js/React app. There's no build step, it's one deployable, and it's light on phones.

Archive: approved PDFs go to `QPG_ARCHIVE_DIR`. Point it at a Google Drive for Desktop folder and they land in Drive with no API keys.

## Hosting (decided)

This PC, through a Cloudflare quick tunnel: `uv run qpg serve --tunnel`. It's free and needs no account.
- Links work only while the PC and the server are on.
- The address changes on every restart.

Later, if needed: a named tunnel with a fixed address, or hosting on Render with Supabase.

## Urdu, Islamiat, Sindhi (in the bank)

- **Books downloaded from STBB:**
  - Urdu Lazmi IX–X, Islamiyat IX–X (Urdu), Sindhi Lazmi IX–X, Asaan Sindhi IX–X;
  - Gulzar-e-Urdu XI and XII, Sindhi Lazmi XI–XII.
  - STBB has no Urdu-medium Islamiyat XI–XII.
- **How they were read:** our page finder reads only English, so they went in rounds instead of whole books.
  1. Index round (`urdu-index`, 3 packs, 105 pages): contents pages, plus 3 pages per book whose printed page number is read.
  2. Exercise round (`urdu-exercises`, 12 packs, 474 pages): the last two printed pages of each lesson, tagged with the lesson number. The index round found 255 lessons; printed pages are mapped to PDF pages through the page numbers read (IX Urdu has two printed pages per PDF page).
  3. Fill-in round (`urdu-fill`, 3 packs, 117 pages): lessons that gave no question get their remaining pages; lessons whose exercise began a page earlier get that page.
  - Lessons still without questions are poems, ghazals and a glossary that have no exercise.
- **Done:**
  - Lesson lists in config/chapters.yaml; 2,139 book questions assembled by lesson.
  - 2022+ past-paper questions in Urdu, Islamiat and Sindhi are put on a lesson when the lesson's title appears in them or they closely match its exercise; the rest (essays, letters, grammar, XI Islamiat, which has no book) go under chapter 0, "General (not from a lesson)".
  - 110 classroom activities (charts, class debates, recitation contests) were rejected; the book prompt now leaves them out.
  - The dashboard lists a subject taught in two languages once per language, e.g. "PST (English)" and "PST (Urdu)".
  - A trial XI Urdu paper builds right-to-left and fits two pages.
- **Next:**
  - Urdu header and labels on Urdu papers (کل نمبر، وقت، سوال) in place of the English ones.
  - Lay out couplet and verse questions in the Urdu template.

## Phase 3: WhatsApp bot (later)

A webhook on the same API. A teacher messages "XI Physics Module 3", gets the review PDF plus the Phase 2 link, and is notified when the print PDFs are archived.
