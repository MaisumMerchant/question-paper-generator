"""Source registry (config/sources.yaml), local file layout, and downloads.

    data/raw/<key>/source.pdf        downloaded PDF
    data/pages/<key>/p0001.jpg       rendered page images
    data/extracted/<key>/p0001.json  model output per page
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import httpx
import yaml

from .. import settings

DATA_DIR = settings.BACKEND_DIR / "data"
SOURCES_FILE = settings.CONFIG_DIR / "sources.yaml"
STBB = "https://ebooks.stbb.edu.pk"
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) qpg-ingest"


@dataclass(frozen=True)
class Source:
    key: str
    kind: str  # "past_paper" | "book"
    klass: str
    subject: str | None = None  # books only; past papers carry several subjects
    title: str = ""
    drive_id: str | None = None
    stbb_id: int | None = None
    language: str = "en"  # books: the language their questions are in

    @property
    def pdf(self) -> Path:
        return DATA_DIR / "raw" / self.key / "source.pdf"

    @property
    def pages_dir(self) -> Path:
        return DATA_DIR / "pages" / self.key

    @property
    def extracted_dir(self) -> Path:
        return DATA_DIR / "extracted" / self.key


@dataclass(frozen=True)
class Registry:
    min_year: int
    sources: dict[str, Source]

    def get(self, key: str) -> Source:
        try:
            return self.sources[key]
        except KeyError:
            raise KeyError(f"unknown source {key!r}; known: {', '.join(self.sources)}") from None

    def select(self, keys: list[str] | None) -> list[Source]:
        """Keys or prefixes ("book-XI" matches every XI book). None = all."""
        if not keys:
            return list(self.sources.values())
        out = [s for s in self.sources.values() if any(s.key == k or s.key.startswith(k) for k in keys)]
        if not out:
            raise KeyError(f"no source matches {keys}")
        return out


@lru_cache(maxsize=1)
def load(path: Path = SOURCES_FILE) -> Registry:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    sources: dict[str, Source] = {}
    for p in data.get("past_papers", []):
        sources[p["key"]] = Source(p["key"], "past_paper", p["class"], title=p.get("title", ""), drive_id=p["drive_id"])
    for b in data.get("stbb_books", []):
        sources[b["key"]] = Source(b["key"], "book", b["class"], subject=b["subject"], stbb_id=b["stbb_id"],
                                   language=b.get("language", "en"))
    return Registry(int(data.get("min_year", 2022)), sources)


def _stream_to(client: httpx.Client, url: str, dest: Path, **kw) -> None:
    tmp = dest.with_suffix(".part")
    with client.stream("GET", url, **kw) as r:
        r.raise_for_status()
        with tmp.open("wb") as f:
            for chunk in r.iter_bytes(1 << 20):
                f.write(chunk)
    if tmp.read_bytes()[:5] != b"%PDF-":
        head = tmp.read_bytes()[:80]
        tmp.unlink()
        raise RuntimeError(f"{url} did not return a PDF (got {head!r})")
    tmp.replace(dest)


def download(src: Source, force: bool = False) -> Path:
    dest = src.pdf
    if dest.exists() and not force:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60, read=600), headers={"User-Agent": _UA}) as c:
        if src.drive_id:
            url = f"https://drive.usercontent.google.com/download?id={src.drive_id}&export=download&confirm=t"
            _stream_to(c, url, dest)
        elif src.stbb_id:
            # The PDF link is tokenized, expires, and only works in the session
            # (cookie + referer) that opened the book page.
            page = f"{STBB}/book.php?id={src.stbb_id}"
            html = c.get(page).raise_for_status().text
            m = re.search(r"pdf_proxy\.php\?[^\"' ]+download=1", html)
            if not m:
                raise RuntimeError(f"no download link on {page}")
            _stream_to(c, f"{STBB}/{m.group(0).replace('&amp;', '&')}", dest, headers={"Referer": page})
        else:
            raise ValueError(f"{src.key} has no download location")
    return dest
