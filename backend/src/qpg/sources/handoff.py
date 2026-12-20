"""Hand pages to an outside vision tool (e.g. Google Antigravity) for transcription.

    data/handoff/INSTRUCTIONS.md          what to do, for every source
    data/handoff/<key>/manifest.json      which pages, with class / subject / chapter hints
    data/handoff/<key>/p0025.jpg          the page images
    data/handoff/<key>/c0004.jpg          a book's table-of-contents pages
    data/extracted/<key>/p0025.json       <- the tool writes one result per page here
    data/extracted/<key>/c0004.json       <- and one per contents page

The prompts and result formats are in prompts.py.
"""

from __future__ import annotations

import json
import shutil

from . import pages as pagemod
from .prompts import (BOOK_SCHEMA, BOOK_SYSTEM, CONTENTS_SCHEMA, CONTENTS_SYSTEM, PAST_PAPER_SCHEMA,
                      PAST_PAPER_SYSTEM, PAGE_NUMBER_SCHEMA, PAGE_NUMBER_SYSTEM)
from .locate import load_plan
from .registry import DATA_DIR, Source

HANDOFF_DIR = DATA_DIR / "handoff"


def instructions() -> str:
    return """# Page transcription task

Each folder under `data/handoff/` is one source (a scanned book or past-paper compilation).
Its `manifest.json` lists the pages to do; each page is an image `pNNNN.jpg` in the same folder.
A book's manifest also lists `contents_pages`: its table of contents, as images `cNNNN.jpg`.

For every page listed in a manifest:

1. Look at the image `data/handoff/<key>/pNNNN.jpg`.
2. Write the result to `data/extracted/<key>/pNNNN.json` (same page number, 4 digits).
   The file must be one JSON object that matches the schema for that source's `kind` below. Nothing
   else in the file: no Markdown, no comments.
3. Skip pages whose result file already exists, so the work can be resumed.

Do not edit anything outside `data/extracted/`. Work page by page; do not guess text you cannot read.
Use the `hints` in the manifest (class, subject, chapter) only as context.

For every page in `contents_pages`, look at `data/handoff/<key>/cNNNN.jpg` and write
`data/extracted/<key>/cNNNN.json` matching the "contents" schema at the end.
For every page in `number_pages`, look at `data/handoff/<key>/nNNNN.jpg` and write
`data/extracted/<key>/nNNNN.json` matching the "page number" schema at the end.

""" + formats()


def formats() -> str:
    """The prompts and JSON schemas, shared by the handoff and the packs."""
    return f"""---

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

---

## contents pages (cNNNN.jpg)

{CONTENTS_SYSTEM}

Schema:

```json
{json.dumps(CONTENTS_SCHEMA, indent=1)}
```

---

## page number pages (nNNNN.jpg)

{PAGE_NUMBER_SYSTEM}

Schema:

```json
{json.dumps(PAGE_NUMBER_SCHEMA, indent=1)}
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
    plan = load_plan(src) if src.kind == "book" else None
    contents = _export_extra(src, folder, "c", plan.contents if plan else [], force)
    probes = _export_extra(src, folder, "n", plan.probes if plan else [], force)
    keep = ({f"p{h['page']:04d}.jpg" for h in todo} | {f"c{n:04d}.jpg" for n in contents}
            | {f"n{n:04d}.jpg" for n in probes})
    for stale in folder.glob("*.jpg"):  # pages the plan no longer wants
        if stale.name not in keep:
            stale.unlink()
    manifest = {"key": src.key, "kind": src.kind, "class": src.klass, "subject": src.subject,
                "output_dir": f"data/extracted/{src.key}", "pages": todo, "contents_pages": contents,
                "number_pages": probes}
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    src.extracted_dir.mkdir(parents=True, exist_ok=True)
    (HANDOFF_DIR / "INSTRUCTIONS.md").write_text(instructions(), encoding="utf-8")
    return len(todo) + len(contents) + len(probes)


def _export_extra(src: Source, folder, prefix: str, numbers: list[int], force: bool) -> list[int]:
    """Contents pages (c) and page-number probes (n): same image, own result file."""
    todo = []
    for n, image in zip(numbers, pagemod.render(src.pdf, src.pages_dir, numbers)):
        target = folder / f"{prefix}{n:04d}.jpg"
        if not force and not _problems(src, src.extracted_dir / f"{prefix}{n:04d}.json"):
            target.unlink(missing_ok=True)
            continue
        shutil.copy2(image, target)
        todo.append(n)
    return todo


def _problems(src: Source, path) -> list[str]:
    """What is wrong with one result file ([] = fine). A missing file is a problem."""
    if not path.exists():
        return [f"{path.name}: missing"]
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        return [f"{path.name}: not UTF-8 ({e})"]
    return check(src, path.name, text)


def check(src: Source, name: str, text: str) -> list[str]:
    """What is wrong with one result named pNNNN / cNNNN / nNNNN.json ([] = fine)."""
    if name.startswith("n"):
        schema, list_key = PAGE_NUMBER_SCHEMA, None
    elif name.startswith("c"):
        schema, list_key = CONTENTS_SCHEMA, "chapters"
    else:
        schema, list_key = (PAST_PAPER_SCHEMA if src.kind == "past_paper" else BOOK_SCHEMA), "items"
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return [f"{name}: not valid JSON ({e})"]
    if not isinstance(data, dict):
        return [f"{name}: not a JSON object"]
    missing = [k for k in schema["required"] if k not in data]
    if missing:
        return [f"{name}: missing {missing}"]
    if list_key is None:
        return [] if isinstance(data.get("printed_page_number"), int) else [f"{name}: page number is not an integer"]
    item_req = schema["properties"][list_key]["items"]["required"]
    out = []
    for i, item in enumerate(data.get(list_key, [])):
        gone = [k for k in item_req if not isinstance(item, dict) or k not in item]
        if gone:
            out.append(f"{name} item {i}: missing {gone}")
    return out


def validate(src: Source) -> list[str]:
    """Check every result file the outside tool has written so far."""
    paths = [p for prefix in "pcn" for p in sorted(src.extracted_dir.glob(f"{prefix}*.json"))]
    return [p for path in paths for p in _problems(src, path)]
