"""Render PDF pages to JPEG images sized for the vision model."""

from __future__ import annotations

from pathlib import Path

import pypdfium2 as pdfium

# Long edge in px: sharp enough for formulas, small enough for vision tools (~1568 px max).
LONG_EDGE_PX = 1568
JPEG_QUALITY = 85


def page_path(pages_dir: Path, number: int) -> Path:
    return pages_dir / f"p{number:04d}.jpg"


def page_count(pdf: Path) -> int:
    doc = pdfium.PdfDocument(str(pdf))
    try:
        return len(doc)
    finally:
        doc.close()


def render(pdf: Path, pages_dir: Path, numbers: list[int] | None = None, force: bool = False) -> list[Path]:
    """Render 1-based page `numbers` (all if None). Existing images are reused."""
    pages_dir.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(pdf))
    out = []
    try:
        for n in numbers or range(1, len(doc) + 1):
            dest = page_path(pages_dir, n)
            if force or not dest.exists():
                page = doc[n - 1]
                w, h = page.get_size()
                image = page.render(scale=LONG_EDGE_PX / max(w, h)).to_pil().convert("RGB")
                image.save(dest, "JPEG", quality=JPEG_QUALITY, optimize=True)
                page.close()
            out.append(dest)
    finally:
        doc.close()
    return out
