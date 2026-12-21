from collections import Counter

from qpg.builder import Blueprint, build, swap
from qpg.ingest import import_records
from qpg.models import Question
from qpg.papers import edit_question

from .conftest import bank, blueprint


def q(**kw):
    base = {"class": "XI", "subject": "Physics", "chapter": 1, "section": "B", "type": "short", "marks": 4,
            "stem": "Define electric current and state its SI unit.", "years_appeared": [2024]}
    base.update(kw)
    return base


def test_exact_duplicate_merges_years(db, policy):
    rep = import_records(db, [q(years_appeared=[2023]), q(stem="define electric current, and state its SI unit",
                                                          years_appeared=[2025])], policy)
    assert rep.added == 1 and rep.merged == 1
    row = db.query(Question).one()
    assert row.years_appeared == [2023, 2025]


def test_reimport_of_original_text_merges_into_edited_row(db, policy):
    stem = "Define electirc curent and state its SI unit."
    import_records(db, [q(stem=stem, years_appeared=[2023])], policy)
    edit_question(db, db.query(Question).one(), "admin", stem="Define electric current and state its SI unit.")
    rep = import_records(db, [q(stem=stem, years_appeared=[2025])], policy)
    assert rep.errors == [] and rep.merged == 1 and rep.added == 0
    row = db.query(Question).one()
    assert row.stem.startswith("Define electric current") and row.years_appeared == [2023, 2025]


def test_cutoff_quarantines_old_book(db, policy):
    rep = import_records(db, [q(years_appeared=[2019, 2021])], policy)
    assert rep.quarantined == 1
    assert db.query(Question).one().status == "quarantined"


def test_per_subject_cutoff_2022(db, policy):
    import_records(db, [q(subject="Chemistry", years_appeared=[2022], stem="What is a mole?")], policy)
    assert db.query(Question).one().status == "approved"


def test_quarantined_question_promoted_when_seen_in_new_paper(db, policy):
    import_records(db, [q(years_appeared=[2020])], policy)
    import_records(db, [q(years_appeared=[2024])], policy)
    row = db.query(Question).one()
    assert row.status == "approved" and row.years_appeared == [2020, 2024]


def test_verified_overrides_cutoff(db, policy):
    import_records(db, [q(years_appeared=[2019], verified_new_syllabus=True)], policy)
    assert db.query(Question).one().status == "approved"


def test_template_clones_share_cluster(db, policy):
    import_records(db, [
        q(stem="A 20 m wire of area 1 mm^2 has resistance 5 ohm. Find its conductivity."),
        q(stem="A 15 m wire of area 2 mm^2 has resistance 3 ohm. Find its conductivity."),
    ], policy)
    rows = db.query(Question).all()
    assert len(rows) == 2 and rows[0].cluster_id == rows[1].cluster_id
    assert {r.match_kind for r in rows} == {"distinct", "template"}


def test_bad_record_does_not_sink_batch(db, policy):
    rep = import_records(db, [q(), {"class": "XIII", "stem": "x"}, q(stem="What is drift velocity?")], policy)
    assert rep.added == 2 and len(rep.errors) == 1


def test_build_one_per_cluster_and_chapter_balance(db, policy):
    recs = bank()
    # Add number-swapped clones of every short question: same cluster, never together.
    clones = [dict(r, stem=r["stem"].replace("number", "number 9")) for r in recs if r["type"] == "short"]
    import_records(db, recs + clones, policy)
    bp = Blueprint.model_validate(blueprint(mcq=12, short=8, long=3))
    res = build(db, bp, seed=7)
    ids = [i for v in res.selection.values() for i in v]
    rows = [db.get(Question, i) for i in ids]
    assert len(ids) == 23 and not res.warnings
    assert len({r.cluster_id for r in rows}) == len(rows)
    chapters = Counter(r.chapter for r in rows if r.section == "A")
    assert set(chapters) == {1, 2, 3, 4} and max(chapters.values()) - min(chapters.values()) <= 1


def test_build_is_reproducible_with_seed(db, policy):
    import_records(db, bank(), policy)
    bp = Blueprint.model_validate(blueprint())
    assert build(db, bp, 42).selection == build(db, bp, 42).selection


def test_shortfall_warns(db, policy):
    import_records(db, bank(n_long=1), policy)
    res = build(db, Blueprint.model_validate(blueprint(long=3)), 1)
    assert any("Section C" in w for w in res.warnings)


def test_swap_prefers_same_chapter_and_new_cluster(db, policy):
    import_records(db, bank(), policy)
    bp = Blueprint.model_validate(blueprint())
    sel = build(db, bp, 3).selection
    old = sel["B"][0]
    new = swap(db, bp, sel, old, seed=99)
    assert new != old and new in sel["B"] and old not in sel["B"]
    assert db.get(Question, new).chapter == db.get(Question, old).chapter
    clusters = [db.get(Question, i).cluster_id for v in sel.values() for i in v]
    assert len(clusters) == len(set(clusters))


def test_section_form_separates_blanks_from_questions(db, policy):
    from qpg.builder import Blueprint, build

    recs = [q(stem=s, chapter=1) for s in ("The capital of Sindh is ________.", "Pakistan came into being in ______.",
                                            "The national language of Pakistan is ________.")]
    recs += [q(stem=f"Explain the {w} of a democracy.", chapter=1) for w in ("meaning", "features", "importance")]
    import_records(db, recs, policy)
    hdr = {"class": "XI", "subject": "Physics"}
    sec = {"code": "A", "title": "A", "type": "short", "count": 3, "section": "B"}
    blanks = build(db, Blueprint(header=hdr, sections=[{**sec, "form": "blank"}]), 1).selection["A"]
    plain = build(db, Blueprint(header=hdr, sections=[{**sec, "form": "question"}]), 1).selection["A"]
    assert all("____" in db.get(Question, i).stem for i in blanks) and len(blanks) == 3
    assert not any("____" in db.get(Question, i).stem for i in plain) and len(plain) == 3


def test_section_max_chars_leaves_out_long_passages(db, policy):
    from qpg.builder import Blueprint, build

    long_cloze = "Fill in the blanks: " + " ".join(f"word{i} ____" for i in range(80))
    import_records(db, [q(stem=long_cloze), q(stem="The capital of Sindh is ________.")], policy)
    bp = Blueprint(header={"class": "XI", "subject": "Physics"},
                   sections=[{"code": "A", "title": "A", "type": "short", "count": 2, "section": "B", "max_chars": 300}])
    picked = build(db, bp, 1).selection["A"]
    assert [db.get(Question, i).stem for i in picked] == ["The capital of Sindh is ________."]
