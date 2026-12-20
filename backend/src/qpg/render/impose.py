"""2-up imposition: each A4 portrait page becomes one A4 landscape sheet with the
page printed twice, side by side, so a stack of sheets is cut down the middle.

    review PDF:  P1, P2            print PDF:  [P1 | P1], [P2 | P2]
"""

from __future__ import annotations

import io

from pypdf import PageObject, PdfReader, PdfWriter, Transformation

A4_LANDSCAPE = (841.89, 595.28)


def impose_2up(pdf_bytes: bytes) -> bytes:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    sheet_w, sheet_h = A4_LANDSCAPE
    half_w = sheet_w / 2

    for page in reader.pages:
        w, h = float(page.mediabox.width), float(page.mediabox.height)
        scale = min(half_w / w, sheet_h / h)
        dx = (half_w - w * scale) / 2
        dy = (sheet_h - h * scale) / 2
        sheet = PageObject.create_blank_page(width=sheet_w, height=sheet_h)
        for x0 in (0.0, half_w):
            t = Transformation().scale(scale).translate(x0 + dx, dy)
            sheet.merge_transformed_page(page, t)
        writer.add_page(sheet)

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
