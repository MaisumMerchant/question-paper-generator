# Build plan

Follows [blueprint.html](blueprint.html) (Exam Paper Pipeline & Architecture Blueprint).

## Phase 1: clean bank and PDF engine (done)

- Question bank for IX–XII: 12,769 questions; 12,163 approved (9,517 English, 1,708 Urdu, 938 Sindhi), 452 flagged, 154 rejected.
  - Sources: 2022+ past papers and every STBB book exercise.
  - Every question is tagged with its chapter from the book's contents pages.
- Dedup: exact repeats merge their years; same-template and loose variants share a cluster; a paper uses at most one question per cluster.
- Paper builder: chapter round-robin, weighted by how often and how recently a question appeared.
- Renderer: LIFE EDUCATION CENTRE house style, auto-fit 14pt → 10pt into the target pages (then wider spacing to fill the last page), 2-up [1|1] [2|2] print PDF.
  - If even 10pt is too long, a compact layout (tighter spacing, more options per row) is tried before a third page.
  - The build tells you when the last page is under 65% full at the largest font, or the paper fits on fewer pages than asked.
- Differences from the blueprint:
  - SQLite locally. Postgres works through `QPG_DATABASE_URL` when hosted.
  - Character n-gram similarity instead of pgvector embeddings. Same rules; it can be swapped later.

## Phase 2: teacher review links and admin dashboard (built)

One editor for the admin and for teachers (no login on a teacher's signed link; opens in WhatsApp's browser):
- The paper is drawn as it prints. Tap the header, a section or a question to change it:
  - Section: questions on the paper, "attempt any N", marks each, parts (a)/(b), name, instruction (written for you
    from the numbers, in the paper's language, or your own), kind, chapters or General, fill-in-the-blanks.
  - Question: change it (same chapter first, never a duplicate of one in the paper), fix a mistake (kept in the bank
    for later papers), write your own, add a picture, make it compulsory, move, remove.
  - Add or remove sections; change pages, module, time, total and chapters.
- Every change keeps the questions already chosen, re-renders both PDFs as a new version and is logged with who made it.
  Any earlier version can be brought back.
- Approve locks the paper and copies the final review and 2-up print PDFs into the archive's class folder.
- A link is signed per paper and teacher, can be stopped, and stops editing once the paper is approved.

Admin dashboard:
- Papers list and New paper (class, subject, chapters): the paper starts from the subject's default layout.
  Defaults: config/paper_presets.yaml (default paper: 10 MCQs × 1, any 6 of 8 short × 4, any 2 of 3 long × 8 = 50),
  or a paper's layout saved with "Use this layout for new papers of this subject".
- Send to a teacher: a link and a WhatsApp button.
- Check questions: flagged questions one at a time (use, fix, add picture, skip, never use).
- The top line says whether teachers can open links.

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

When it needs to be always on (and for the WhatsApp bot, which needs a fixed address):
- This PC with a named Cloudflare tunnel: a domain (about $10 a year) gives a fixed address; the PC must stay on.
- Oracle Cloud "Always Free" VM: free and always on; sign-up asks for a card for verification.
- A small paid server (Hetzner, DigitalOcean): about $4–6 a month, the simplest dependable option.
- Not GitHub Pages: it serves only fixed files, and this app runs Python, a database and PDF rendering.
- Not Render's free plan: it sleeps when idle and loses saved files without an outside database.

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
| 13 | With the default 12 / 8 / 3, many science papers left page 2 20–45% empty | Fixed: font grows up to 14pt and spacing widens; new default 10 / any 6 of 8 / any 2 of 3. Most papers now fill 70–100% of page 2 |
| 15 | X PST (Urdu), XI Islamiat and XII PST fill only one page (small banks) | Open: the paper says so; set Pages to 1 or add questions |
| 16 | Paper structure was fixed per preset; no "attempt any", marks, compulsory or parts | Fixed: everything is editable on the paper, by the admin and by teachers |
| 14 | "General" (chapter 0) still holds some couplets and passages that belong to a lesson | Open: placement only matches titles and close text; a teacher can still pick them |

## Phase 3: WhatsApp bot (later, decided 2026-12-21)

Meta's WhatsApp Cloud API has no monthly fee: replies within 24 hours of a teacher's message are free; messages the bot
starts (e.g. "your paper was approved") are charged per message. It needs a Meta Business account, a phone number not
on the WhatsApp app, and a fixed, always-on HTTPS address (see Hosting). Unofficial WhatsApp Web libraries break
WhatsApp's terms and risk a ban.

A webhook on the same API. A teacher messages "XI Physics Module 3", gets the review PDF plus the Phase 2 link, and is notified when the print PDFs are archived.
