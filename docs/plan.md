# Build plan

Follows [blueprint.html](blueprint.html) (Exam Paper Pipeline & Architecture Blueprint).

## Phase 1: clean bank and PDF engine (done)

- Question bank for IX–XII: 12,769 questions; 12,163 approved (9,517 English, 1,708 Urdu, 938 Sindhi), 452 flagged, 154 rejected.
  - Sources: 2022+ past papers and every STBB book exercise.
  - Every question is tagged with its chapter from the book's contents pages.
- Dedup: exact repeats merge their years; same-template and loose variants share a cluster; a paper uses at most one question per cluster.
- Paper builder: chapter round-robin, weighted by how often and how recently a question appeared.
- Renderer: LIFE EDUCATION CENTRE house style, auto-fit 11.8pt → 10pt into the target pages, 2-up [1|1] [2|2] print PDF.
  - If even 10pt is too long, a compact layout (tighter spacing, more options per row) is tried before a third page.
  - The build tells you when the last page is under 65% full at the largest font, or the paper fits on fewer pages than asked.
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
- Build a paper: class, subject, module, chapters, and a list of sections filled in from the subject's preset
  (config/paper_presets.yaml; per class where needed, e.g. "XI Islamiat"). Each section: type, how many,
  items (any / no fill-in-the-blanks / fill-in-the-blanks only), from (ticked chapters / General / every chapter).
- Papers list: versions, status, PDFs, and "create review link" with a WhatsApp share button.
- Flagged queue: questions waiting for review (missing figure, reading passage, chapter mismatch). Approve, edit, attach a figure, or reject.
  Filters list every class and subject that has flagged questions, with counts.
- The top line shows the address review links use, or warns while the tunnel is down.

Frontend: plain HTML pages served by the FastAPI app instead of a separate Next.js/React app. There's no build step, it's one deployable, and it's light on phones.

Archive (decided 2026-12-21: local only): approved PDFs go to `backend/storage/approved/<class>/`. `QPG_ARCHIVE_DIR` can point elsewhere.

## Hosting (decided)

This PC, through a Cloudflare quick tunnel: `uv run qpg serve --tunnel`. It's free and needs no account.
- Links work only while the PC and the server are on.
- The address changes on every restart. The server starts at once; the tunnel keeps retrying in the background and
  restarts itself if cloudflared stops. Links are signed independently of the address, so after a restart the
  Papers tab's WhatsApp button sends the same link at the new address.
- We request the tunnel ourselves and run cloudflared with it: one of Cloudflare's two addresses for the tunnel
  service doesn't answer from this network, and cloudflared's own request kept timing out on it.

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
  - Urdu and Sindhi papers print their header, totals and question numbers in the paper's language; couplets print
    as two centred halves; MCQ options use الف/ب/ج/د.

## Known issues

| # | Issue | State |
|---|---|---|
| 1 | Tunnel took cloudflared's API host as the public address | Fixed |
| 2 | Quick tunnel failed or died, and the server waited for it | Fixed: background retries and restart; own tunnel request |
| 3 | Urdu/Sindhi papers printed English header and labels | Fixed |
| 4 | No MCQs for PST (X, XII) or XI Islamiat; few for Asaan Sindhi | Presets use fill-in-the-blanks (X PST, Asaan Sindhi) or past-paper sections (XII PST, XI Islamiat) |
| 5 | 1,137 flagged questions | 685 English/Computer text questions approved (flag was only for a picture on the page); 452 left, mostly figures in Maths/Physics/Chemistry and English tasks that point at material not included |
| 6 | No 65% fill check, no compact fallback | Fixed |
| 7 | Archive to Drive | Not needed: local archive by choice |
| 8 | Flagged filters missed subjects with no approved questions | Fixed |
| 9 | Language papers need their own sections | Presets per subject, chapter 0 "General" for essays, letters, verses |
| 10 | English book exercises carried classroom wording ("work in pairs… share with your partner") | 110 reworded, 44 oral/group-only tasks rejected |
| 11 | Long cloze passages made English papers spill onto a third page | Grammar section capped at 600 characters per item |
| 12 | Browsers kept old copies of the dashboard and review page after updates | Pages and scripts sent with `Cache-Control: no-cache` |
| 13 | With the default 12 / 8 / 3, many science papers leave page 2 20–45% empty | Open: counts depend on the marks scheme; the build says so. Raise counts in the preset or per paper |
| 14 | "General" (chapter 0) still holds some couplets and passages that belong to a lesson | Open: placement only matches titles and close text; a teacher can still pick them |

## Phase 3: WhatsApp bot (later, decided 2026-12-21)

A webhook on the same API. A teacher messages "XI Physics Module 3", gets the review PDF plus the Phase 2 link, and is notified when the print PDFs are archived.
