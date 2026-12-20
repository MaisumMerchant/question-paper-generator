"""Hand pages to an outside vision tool (e.g. Google Antigravity) for transcription.

    data/handoff/INSTRUCTIONS.md          what to do, for every source
    data/handoff/<key>/manifest.json      which pages, with class / subject / chapter hints
    data/handoff/<key>/p0025.jpg          the page images
    data/extracted/<key>/p0025.json       <- the tool writes one result per page here

The result format is the same JSON schema the Claude extractor uses, so
`qpg sources assemble` works the same whichever tool read the pages.
"""

from __future__ import annotations

import json
import shutil

from . import pages as pagemod
from .extract import BOOK_SCHEMA, BOOK_SYSTEM, PAST_PAPER_SCHEMA, PAST_PAPER_SYSTEM
from .locate import load_plan
from .registry import DATA_DIR, Source

HANDOFF_DIR = DATA_DIR / "handoff"


def instructions() -> str:
    return f"""# Page transcription task

Each folder under `data/handoff/` is one source (a scanned book or past-paper compilation).
Its `manifest.json` lists the pages to do; each page is an image `pNNNN.jpg` in the same folder.

For every page listed in a manifest:

1. Look at the image `data/handoff/<key>/pNNNN.jpg`.
2. Write the result to `data/extracted/<key>/pNNNN.json` (same page number, 4 digits).
   The file must be one JSON object that matches the schema for that source's `kind` below. Nothing
   else in the file: no Markdown, no comments.
3. Skip pages whose result file already exists, so the work can be resumed.

Do not edit anything outside `data/extracted/`. Work page by page; do not guess text you cannot read.
Use the `hints` in the manifest (class, subject, chapter) only as context.

---

## kind = "past_paper"

{PAST_PAPER_SYSTEM}

Schema:

```json
{json.dumps(PAST_PAPER_SCHEMA, indent=1)}
```

---

## kind = "book"

{BOOK_SYSTEM}

Schema:

```json
{json.dumps(BOOK_SCHEMA, indent=1)}
```
"""


def selected_pages(src: Source) -> tuple[list[int], dict[int, int]]:
    """Pages to transcribe and chapter hints. Books: located exercise pages only."""
    total = pagemod.page_count(src.pdf)
    if src.kind == "past_paper":
        return list(range(1, total + 1)), {}
    plan = load_plan(src)
    if plan is None:
        raise RuntimeError(f"{src.key}: run `qpg sources locate {src.key}` first")
    return plan.pages, plan.chapter_of


def export(src: Source, force: bool = False) -> int:
    numbers, chapters = selected_pages(src)
    folder = HANDOFF_DIR / src.key
    folder.mkdir(parents=True, exist_ok=True)
    rendered = pagemod.render(src.pdf, src.pages_dir, numbers)
    todo = []
    for n, image in zip(numbers, rendered):
        if not force and not _problems(src, src.extracted_dir / f"p{n:04d}.json"):
            (folder / image.name).unlink(missing_ok=True)  # done: tidy the handoff folder
            continue
        shutil.copy2(image, folder / image.name)
        hint = {"page": n, "class": src.klass}
        if src.subject:
            hint["subject"] = src.subject
        if n in chapters:
            hint["chapter_number_hint"] = chapters[n]
        todo.append(hint)
    manifest = {"key": src.key, "kind": src.kind, "class": src.klass, "subject": src.subject,
                "output_dir": f"data/extracted/{src.key}", "pages": todo}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    src.extracted_dir.mkdir(parents=True, exist_ok=True)
    (HANDOFF_DIR / "INSTRUCTIONS.md").write_text(instructions(), encoding="utf-8")
    return len(todo)


def _problems(src: Source, path) -> list[str]:
    """What is wrong with one result file ([] = fine). A missing file is a problem."""
    if not path.exists():
        return [f"{path.name}: missing"]
    schema = PAST_PAPER_SCHEMA if src.kind == "past_paper" else BOOK_SCHEMA
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        return [f"{path.name}: not valid JSON ({e})"]
    if not isinstance(data, dict):
        return [f"{path.name}: not a JSON object"]
    missing = [k for k in schema["required"] if k not in data]
    if missing:
        return [f"{path.name}: missing {missing}"]
    item_req = schema["properties"]["items"]["items"]["required"]
    out = []
    for i, item in enumerate(data.get("items", [])):
        gone = [k for k in item_req if k not in item]
        if gone:
            out.append(f"{path.name} item {i}: missing {gone}")
    return out


def validate(src: Source) -> list[str]:
    """Check every result file the outside tool has written so far."""
    return [p for path in sorted(src.extracted_dir.glob("p*.json")) for p in _problems(src, path)]
