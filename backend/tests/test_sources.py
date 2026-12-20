import json

import pytest

from qpg.ingest import import_records
from qpg.models import Question
from qpg.sources import assemble, extract, pages
from qpg.sources.registry import Source


@pytest.fixture
def src(tmp_path, monkeypatch):
    monkeypatch.setattr("qpg.sources.registry.DATA_DIR", tmp_path)
    return Source("past-XI", "past_paper", "XI", title="t", drive_id="x")


def q(stem, options=(), fig=False):
    return {"stem": stem, "options": list(options), "needs_figure": fig}


def entry(year, *questions, cont=False):
    return {"kind": "entry", "chapter_number": 0, "chapter_title": "", "section": "", "year": year,
            "continues_previous_page": cont, "questions": list(questions)}


def chapter(n, title):
    return {"kind": "chapter", "chapter_number": n, "chapter_title": title, "section": "", "year": 0,
            "continues_previous_page": False, "questions": []}


def section(s):
    return {"kind": "section", "chapter_number": 0, "chapter_title": "", "section": s, "year": 0,
            "continues_previous_page": False, "questions": []}


def write_pages(s, *page_items, header="CHEMISTRY"):
    s.extracted_dir.mkdir(parents=True, exist_ok=True)
    for i, items in enumerate(page_items, 1):
        (s.extracted_dir / f"p{i:04d}.json").write_text(
            json.dumps({"subject_in_header": header, "items": items}), encoding="utf-8")
    return len(page_items)


def test_past_paper_context_carries_across_pages_and_years_filter(src):
    n = write_pages(
        src,
        [chapter(1, "STOICHIOMETRY"), section("B"),
         entry(2025, q("Calculate the volume of CO_{2} at STP."), q("200 g of K_{2}Cr_{2}O_{7} reacted with")),
         ],
        [entry(0, q("concentrated H_{2}SO_{4}. Calculate the mass of oxygen."), cont=True),
         entry(2021, q("Define limiting reactant.")),
         section("C"), entry(2023, q("Explain the law of mass action.", fig=True))],
    )
    rep = assemble.past_paper(src, n, min_year=2022)
    stems = [r["stem"] for r in rep.records]
    assert len(rep.records) == 3 and rep.skipped["before 2022"] == 1
    assert stems[1].endswith("reacted with concentrated H_{2}SO_{4}. Calculate the mass of oxygen.")
    b, c = rep.records[1], rep.records[2]
    assert (b["subject"], b["chapter"], b["section"], b["type"], b["years_appeared"]) == (
        "Chemistry", 1, "B", "short", [2025])
    assert (c["section"], c["type"], c["needs_review"]) == ("C", "long", True)


def test_subject_change_resets_chapter(src):
    n = write_pages(src, [chapter(3, "X"), section("B"), entry(2024, q("Chem question one here."))])
    (src.extracted_dir / "p0002.json").write_text(json.dumps(
        {"subject_in_header": "PHYSICS", "items": [entry(2024, q("Orphan physics question."))]}), encoding="utf-8")
    rep = assemble.past_paper(src, 2, 2022)
    assert len(rep.records) == 1 and rep.skipped["no chapter"] == 1


def test_mcq_detected_by_options(src):
    n = write_pages(src, [chapter(2, "Atomic"), section("A"), entry(2024, q("Unit of charge is:", ["C", "A", "V", "W"]))])
    r = assemble.past_paper(src, n, 2022).records[0]
    assert r["type"] == "mcq" and r["options"] == ["C", "A", "V", "W"]


def test_book_exercises_only_and_continuation(tmp_path, monkeypatch):
    monkeypatch.setattr("qpg.sources.registry.DATA_DIR", tmp_path)
    s = Source("book-XI-Chemistry", "book", "XI", subject="Chemistry", stbb_id=206)
    s.extracted_dir.mkdir(parents=True)

    def item(t, stem, opts=(), cont=False):
        return {"type": t, "stem": stem, "options": list(opts), "needs_figure": False, "continues_previous_page": cont}

    pages_ = [
        {"page_kind": "chapter_start", "chapter_number": 1, "chapter_title": "Stoichiometry", "items": []},
        {"page_kind": "other", "chapter_number": 0, "chapter_title": "", "items": [item("short", "in-text box")]},
        {"page_kind": "exercise", "chapter_number": 0, "chapter_title": "",
         "items": [item("mcq", "Generally actual yield is:", ["greater", "less", "equal", "varies"]),
                   item("long", "Define mole and")]},
        {"page_kind": "exercise", "chapter_number": 0, "chapter_title": "",
         "items": [item("long", "explain Avogadro's number.", cont=True), item("numerical", "Find moles in 10 g CaCO_{3}.")]},
    ]
    for i, p in enumerate(pages_, 1):
        (s.extracted_dir / f"p{i:04d}.json").write_text(json.dumps(p), encoding="utf-8")
    recs = assemble.book(s, 4).records
    assert [r["section"] for r in recs] == ["A", "C", "B"]
    assert recs[1]["stem"] == "Define mole and explain Avogadro's number."
    assert all(r["verified_new_syllabus"] and r["chapter"] == 1 for r in recs)


def test_assembled_records_import_and_figures_are_flagged(db, policy, src):
    n = write_pages(src, [chapter(1, "S"), section("B"),
                          entry(2024, q("Define mole.")), entry(2023, q("Label the apparatus.", fig=True))])
    rep = import_records(db, assemble.past_paper(src, n, 2022).records, policy)
    assert rep.added == 2 and rep.flagged == 1 and not rep.errors
    assert {r.status for r in db.query(Question)} == {"approved", "flagged"}


def test_request_params_shape(tmp_path):
    img = tmp_path / "p.jpg"
    img.write_bytes(b"\xff\xd8fake")
    s = Source("past-XI", "past_paper", "XI", drive_id="x")
    p = extract._params(s, img, 3)
    assert p["model"] == "claude-opus-5-5" and "thinking" not in p
    assert p["output_config"]["format"]["schema"] is extract.PAST_PAPER_SCHEMA
    assert p["messages"][0]["content"][0]["type"] == "image"


def test_parse_range():
    assert pages.parse_range("1-3,7,9-", 10) == [1, 2, 3, 7, 9, 10]
    assert pages.parse_range(None, 3) == [1, 2, 3]
