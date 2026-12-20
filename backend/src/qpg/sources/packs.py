"""Zip packs of pages for a chat tool (Gemini, Antigravity...) and reading back its results.

    qpg sources pack       data/packs/pack-001.zip ...: page images + INSTRUCTIONS.md + manifest.json
    qpg sources unpack     results zip(s) or folders -> data/extracted/<key>/pNNNN.json

Inside a pack every file is flat and named after its source: `book-XI-Physics__p0025.jpg`.
The tool returns `book-XI-Physics__p0025.json`; unpack checks it and puts it in place.
Packs only hold pages without a valid result yet, so packing again after an
unpack leaves out what is done.
"""

from __future__ import annotations

import json
import re
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import handoff
from .registry import DATA_DIR, Registry, Source

PACKS_DIR = DATA_DIR / "packs"
PACK_SIZE = 40
_NAME = re.compile(r"^(?P<key>[A-Za-z0-9-]+)__(?P<page>[pcn]\d{4})\.json$")
_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$")


def pack_instructions(label: str, count: int) -> str:
    return f"""# Transcription pack {label}

This zip holds {count} scanned page images and `manifest.json`.
Image names are `<source>__pNNNN.jpg` (a page with exam questions), `<source>__cNNNN.jpg`
(a possible page of a book's table of contents) or `<source>__nNNNN.jpg` (a page whose printed page
number is wanted). `manifest.json` gives each image's `kind` (past_paper, book, contents or
page_number), class, subject and, for book pages, a chapter hint.

For EVERY image:

1. Read the page.
2. Write one JSON file with the same name ending in `.json` instead of `.jpg`
   (`book-XI-Physics__p0025.jpg` -> `book-XI-Physics__p0025.json`).
   The file holds only the JSON object matching the schema for the image's kind below:
   no Markdown fences, no commentary. A page without questions still gets its file
   (with an empty list).

Return all the JSON files together as ONE zip file named `{label}-json.zip`. Do not guess text
you cannot read.

Kinds: past_paper pages use the "past_paper" schema, book pages the "book" schema,
contents pages (`cNNNN`) the "contents" schema, page_number pages (`nNNNN`) the "page number" schema.

{handoff.formats()}"""


def _todo(src: Source, include_done: bool = False) -> list[tuple[str, Path, dict]]:
    """(name in pack, image, manifest entry) for this source's pages without a valid result
    (every page with `include_done`)."""
    folder = handoff.HANDOFF_DIR / src.key
    manifest_path = folder / "manifest.json"
    if not manifest_path.exists():
        return []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    out = []
    for hint in manifest.get("pages", []):
        name = f"p{hint['page']:04d}"
        if include_done or handoff._problems(src, src.extracted_dir / f"{name}.json"):
            entry = {"kind": src.kind, **{k: v for k, v in hint.items() if k != "page"}, "page": hint["page"]}
            out.append((f"{src.key}__{name}", folder / f"{name}.jpg", entry))
    for n in manifest.get("contents_pages", []):
        name = f"c{n:04d}"
        if include_done or handoff._problems(src, src.extracted_dir / f"{name}.json"):
            entry = {"kind": "contents", "class": src.klass, "subject": src.subject, "page": n}
            out.append((f"{src.key}__{name}", folder / f"{name}.jpg", entry))
    for n in manifest.get("number_pages", []):
        name = f"n{n:04d}"
        if include_done or handoff._problems(src, src.extracted_dir / f"{name}.json"):
            out.append((f"{src.key}__{name}", folder / f"{name}.jpg", {"kind": "page_number", "page": n}))
    return [t for t in out if t[1].exists()]


def pack(sources: list[Source], name: str, size: int = PACK_SIZE, include_done: bool = False) -> list[Path]:
    """Write packs of `size` pages as data/packs/<name>/<name>-NNN.zip, replacing an
    earlier set of the same name (other sets are left alone). Returns the zip paths."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name):
        raise ValueError("pack name: lowercase letters, digits and dashes, e.g. urdu-index")
    pages = [t for s in sources for t in _todo(s, include_done)]
    folder = PACKS_DIR / name
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    paths = []
    for i in range(0, len(pages), size):
        chunk = pages[i : i + size]
        label = f"{name}-{i // size + 1:03d}"
        path = folder / f"{label}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:  # JPEGs do not compress
            z.writestr("INSTRUCTIONS.md", pack_instructions(label, len(chunk)))
            z.writestr("manifest.json", json.dumps({n: entry for n, _, entry in chunk}, indent=1))
            for img_name, image, _ in chunk:
                z.write(image, f"{img_name}.jpg")
        paths.append(path)
    return paths


@dataclass
class UnpackReport:
    saved: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _results(path: Path):
    """(file name, text) of every JSON result in a zip, a folder, or a single file."""
    if path.is_dir():
        for f in sorted(path.rglob("*.json")):
            yield f.name, f.read_bytes()
    elif path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                name = Path(info.filename).name
                if name.lower().endswith(".zip"):  # a zip inside the zip
                    raise ValueError(f"{path.name} contains {name}: unzip it and pass that instead")
                if name.endswith(".json") and not info.is_dir():
                    yield name, z.read(info)
    else:
        yield path.name, path.read_bytes()


def unpack(paths: list[Path], registry: Registry, force: bool = False) -> UnpackReport:
    """Check each returned result and save the good ones. An existing valid result is
    kept unless `force`."""
    rep = UnpackReport()
    for path in paths:
        for name, raw in _results(path):
            if name == "manifest.json":
                continue
            m = _NAME.match(name)
            if not m:
                rep.problems.append(f"{name}: not named <source>__pNNNN.json (or cNNNN / nNNNN)")
                continue
            src = registry.sources.get(m["key"])
            if src is None:
                rep.problems.append(f"{name}: unknown source {m['key']}")
                continue
            try:
                text = _FENCE.sub("", raw.decode("utf-8-sig"))
            except UnicodeDecodeError:
                rep.problems.append(f"{name}: not UTF-8")
                continue
            target = src.extracted_dir / f"{m['page']}.json"
            problems = handoff.check(src, target.name, text)
            if problems:
                rep.problems += [f"{m['key']}: {p}" for p in problems]
                continue
            if target.exists() and not force and not handoff._problems(src, target):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(json.loads(text), ensure_ascii=False, indent=1), encoding="utf-8")
            rep.saved.append(f"{m['key']}/{target.name}")
    return rep
