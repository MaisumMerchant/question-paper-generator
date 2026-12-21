import io

import pytest
from pypdf import PdfReader, PdfWriter

from qpg.render.impose import impose_2up

from .conftest import bank, blueprint


def _blank_pdf(pages: int) -> bytes:
    w = PdfWriter()
    for _ in range(pages):
        w.add_blank_page(width=595.28, height=841.89)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def test_impose_2up_one_landscape_sheet_per_page():
    sheets = PdfReader(io.BytesIO(impose_2up(_blank_pdf(2)))).pages
    assert len(sheets) == 2
    for s in sheets:
        assert round(float(s.mediabox.width)) == 842 and round(float(s.mediabox.height)) == 595


engine = pytest.importorskip("qpg.render.engine", reason="Pango/WeasyPrint not available")


def test_fmt_sup_sub_and_escaping():
    assert str(engine.fmt("x^2 + H_2O <b>")) == "x<sup>2</sup> + H<sub>2</sub>O &lt;b&gt;"


def test_paper_fits_two_pages_with_section_b_on_page_one(db, policy):
    from pypdf import PdfReader as R

    from qpg import papers
    from qpg.ingest import import_records

    import_records(db, bank(), policy)
    # Few MCQs: Section A leaves room, so Section B must start on page 1.
    paper, warnings = papers.create(db, blueprint(mcq=5, short=8, long=3), seed=5)
    v = paper.latest
    assert not [w for w in warnings if "full at the largest font" not in w] and not v.overflow
    assert v.pages <= 2 and engine.MIN_PT <= v.font_pt <= engine.MAX_PT

    page1 = R(v.review_pdf).pages[0].extract_text()
    assert "SECTION 'B'" in page1, "Section B should start on page 1 when there is room"

    printed = R(v.print_pdf).pages
    assert len(printed) == v.pages
    assert float(printed[0].mediabox.width) > float(printed[0].mediabox.height)


def test_bigger_paper_shrinks_font(db, policy):
    from qpg import papers
    from qpg.ingest import import_records

    import_records(db, bank(n_mcq=40, n_short=30, n_long=10), policy)
    small, _ = papers.create(db, blueprint(mcq=8, short=5, long=2), seed=1)
    big, _ = papers.create(db, blueprint(mcq=20, short=12, long=4), seed=1)
    assert big.latest.font_pt <= small.latest.font_pt


def test_overflow_is_flagged(db, policy):
    from qpg import papers
    from qpg.ingest import import_records

    import_records(db, bank(n_mcq=60, n_short=40, n_long=12), policy)
    paper, _ = papers.create(db, blueprint(mcq=60, short=40, long=12, target_pages=1), seed=1)
    assert paper.latest.overflow and paper.latest.font_pt == engine.MIN_PT and paper.latest.pages > 1


def test_urdu_renders(db, policy):
    from qpg import papers
    from qpg.ingest import import_records

    stems = [
        ("برقی رو کی اکائی کیا ہے؟", ["ایمپیئر", "وولٹ", "اوہم", "واٹ"]),
        ("قوت کی اکائی کون سی ہے؟", ["نیوٹن", "جول", "پاسکل", "واٹ"]),
        ("روشنی کی رفتار سب سے زیادہ کس میں ہوتی ہے؟", ["خلا", "پانی", "شیشہ", "ہوا"]),
        ("توانائی کی بچت کا قانون کس نے پیش کیا؟", ["جول", "نیوٹن", "آئن سٹائن", "گیلیلیو"]),
        ("آواز کی لہریں کس قسم کی ہوتی ہیں؟", ["طولی", "عرضی", "برقی مقناطیسی", "کوئی نہیں"]),
        ("دباؤ کی اکائی کیا ہے؟", ["پاسکل", "نیوٹن", "جول", "کولمب"]),
    ]
    recs = [{"class": "XI", "subject": "Physics", "chapter": 1, "section": "A", "type": "mcq", "marks": 1,
             "language": "ur", "years_appeared": [2024], "stem": s, "options": o} for s, o in stems]
    import_records(db, recs, policy)
    bp = blueprint(mcq=6)
    bp["language"] = "ur"
    bp["sections"] = bp["sections"][:1]
    bp["target_pages"] = 1
    paper, warnings = papers.create(db, bp, seed=1)
    assert not [w for w in warnings if "full at the largest font" not in w] and paper.latest.pages == 1


def test_couplet_halves_side_by_side_only_in_urdu_script():
    out = str(engine.fmt("درج ذیل شعر کی تشریح کیجیے:\n(۱) اُسی سے دور رہا ------ گئی یہ عمرِ عزیز"))
    assert '<table class="sher"><tr><td class="sher-label">(۱)</td><td>اُسی سے دور رہا</td><td>گئی یہ عمرِ عزیز</td>' in out
    assert "<td>" in str(engine.fmt("سارا ہے کام تیرا\tسارا ہے نام تیرا"))
    assert "sher" not in str(engine.fmt("The cat ---- on the mat."))


def test_urdu_paper_header_and_numbering():
    from qpg.builder import Blueprint

    bp = Blueprint.model_validate({
        "header": {"institute": "LIFE EDUCATION CENTRE", "module": 3, "class": "XI", "subject": "Urdu",
                   "total_marks": 50, "time": "2 گھنٹے"},
        "language": "ur",
        "sections": [{"code": "B", "title": "حصہ ب", "type": "short", "count": 1}],
    })
    head = engine.header_lines(bp)
    assert head == {"module": "ماڈیول نمبر 3", "klass": "جماعت یازدہم — اردو", "marks": "کل نمبر: 50",
                    "time": "کل وقت: 2 گھنٹے"}
    assert engine.LABELS["ur"]["q"].format(n=2) == "سوال 2:"


def test_layout_notes_for_short_and_long_papers():
    from types import SimpleNamespace

    from qpg.papers import layout_notes

    short = SimpleNamespace(overflow=False, pages=2, font_pt=engine.MAX_PT, last_page_fill=0.25)
    assert "25% full" in layout_notes(short, 2)[0]
    fine = SimpleNamespace(overflow=False, pages=2, font_pt=11.0, last_page_fill=0.4)
    assert layout_notes(fine, 2) == []  # font already shrunk: the page is as full as it gets
    long = SimpleNamespace(overflow=True, pages=3, font_pt=engine.MIN_PT, last_page_fill=0.3)
    assert "takes 3" in layout_notes(long, 2)[0]


def test_compact_layout_packs_more_options_per_row():
    opts = [{"text": "a fairly long option text"}] * 4  # 25 characters
    assert engine.option_columns(opts) == 2 and engine.option_columns(opts, compact=True) == 2
    opts = [{"text": "twenty-character opt"}] * 4
    assert engine.option_columns(opts) == 2 and engine.option_columns(opts, compact=True) == 4
