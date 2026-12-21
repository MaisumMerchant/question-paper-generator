"""Changing a paper's layout: counts, attempt, marks, compulsory, parts, undo."""

from __future__ import annotations

import pytest

from qpg import papers, wording
from qpg.builder import Blueprint
from qpg.ingest import import_records
from qpg.models import Question

from .conftest import bank

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def plain_bp(**sections):
    return {
        "header": {"class": "XI", "subject": "Physics", "time": "2 hours"},
        "sections": [
            {"code": "A", "type": "mcq", "count": 10, "marks_each": 1},
            {"code": "B", "type": "short", "count": 8, "attempt": 6, "marks_each": 4},
            {"code": "C", "type": "long", "count": 3, "attempt": 2, "marks_each": 8},
        ],
    }


@pytest.fixture
def paper(db, policy):
    import_records(db, bank(), policy)
    p, _ = papers.create(db, plain_bp(), seed=3)
    return p


def clusters(db, selection):
    return [db.get(Question, i).cluster_id for ids in selection.values() for i in ids]


def test_marks_add_up_and_instruction_is_written_from_the_counts():
    bp = Blueprint.model_validate(plain_bp())
    assert bp.total_marks() == 50
    assert wording.section_title(bp, 1) == "SECTION 'B' (Short Questions) (24 Marks)"
    assert wording.section_instruction(bp, bp.sections[1]) == "Attempt any 6 questions. Each question carries 4 marks."
    assert wording.section_instruction(bp, bp.sections[0]) == "Choose the correct answer."
    ur = Blueprint.model_validate({**plain_bp(), "language": "ur"})
    assert wording.section_title(ur, 1) == "حصہ ب (مختصر سوالات) (24 نمبر)"
    assert wording.section_instruction(ur, ur.sections[1]) == "کوئی سے 6 سوالات کے جواب دیجیے۔ ہر سوال کے 4 نمبر ہیں۔"


def test_layout_change_keeps_questions_and_tops_up(db, paper):
    before = {k: list(v) for k, v in paper.latest.selection.items()}
    layout = plain_bp()
    layout["sections"][1].update(count=10, attempt=7)  # two more short questions
    layout["sections"][2].update(count=2)  # one long question fewer
    papers.change_layout(db, paper, {"sections": layout["sections"]}, by="Ayesha")
    after = paper.latest.selection
    assert after["B"][:8] == before["B"] and len(after["B"]) == 10
    assert after["C"] == before["C"][:2]
    assert after["A"] == before["A"]
    cl = clusters(db, after)
    assert len(cl) == len(set(cl))  # no cluster twice
    assert "Ayesha" in paper.latest.note and "section B" in paper.latest.note


def test_new_section_and_removed_section(db, paper):
    layout = plain_bp()
    sections = [layout["sections"][0], layout["sections"][2], {"type": "short", "count": 3, "marks_each": 2}]
    papers.change_layout(db, paper, {"sections": sections}, by="admin")
    bp = Blueprint.model_validate(paper.blueprint)
    assert [s.code for s in bp.sections][:2] == ["A", "C"] and len(paper.latest.selection) == 3
    new_code = bp.sections[2].code
    assert len(paper.latest.selection[new_code]) == 3


def test_parts_group_questions_under_one_number(db, paper):
    from qpg.render.engine import to_html

    layout = plain_bp()
    layout["sections"][1].update(count=2, parts=2, attempt=None)
    papers.change_layout(db, paper, {"sections": layout["sections"]}, by="admin")
    sel = paper.latest.selection
    assert len(sel["B"]) == 4
    bp = Blueprint.model_validate(paper.blueprint)
    html = to_html(bp, sel, {q.id: q for q in db.query(Question).all()}, 12)
    assert html.count('<td class="num">Q.') == 2 + 3  # B: 2 numbered questions of 2 parts; C: 3
    assert html.count('<td class="num">(b)</td>') >= 2


def test_compulsory_remove_move_and_undo(db, paper):
    from qpg.render.engine import to_html

    first, second = paper.latest.selection["B"][:2]
    papers.set_compulsory(db, paper, second, True, by="admin")
    html = to_html(Blueprint.model_validate(paper.blueprint), paper.latest.selection,
                   {q.id: q for q in db.query(Question).all()}, 12)
    assert "(Compulsory)" in html
    papers.move_question(db, paper, second, -1, by="admin")
    assert paper.latest.selection["B"][:2] == [second, first]
    papers.remove_question(db, paper, first, by="admin")
    bp = Blueprint.model_validate(paper.blueprint)
    assert bp.sections[1].count == 7 and first not in paper.latest.selection["B"]
    papers.restore(db, paper, 1, by="admin")
    assert Blueprint.model_validate(paper.blueprint).sections[1].count == 8
    assert paper.latest.selection == paper.versions[0].selection


def test_short_paper_grows_to_fill_its_pages(db, policy):
    from qpg.render.engine import BASE_PT

    import_records(db, bank(), policy)
    bp = plain_bp()
    bp["sections"][0]["count"] = 4
    bp["sections"][1].update(count=2, attempt=None)
    bp["sections"][2].update(count=1, attempt=None)
    bp["target_pages"] = 1
    p, notes = papers.create(db, bp, seed=2)
    assert p.latest.pages == 1 and p.latest.font_pt > BASE_PT


def test_save_as_default_is_used_for_the_next_paper(db, paper):
    layout = plain_bp()
    layout["sections"][1].update(count=6, attempt=5, marks_each=5)
    papers.change_layout(db, paper, {"sections": layout["sections"]}, by="admin")
    assert papers.save_as_default(db, paper) == "XI Physics (English)"
    new, _ = papers.new_paper(db, "XI", "Physics", "en")
    s = Blueprint.model_validate(new.blueprint).sections[1]
    assert (s.count, s.attempt, s.marks_each) == (6, 5, 5)


def test_teacher_can_change_layout_but_not_after_approval(db, paper, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from qpg import api, links

    monkeypatch.setenv("QPG_SECRET", "test-secret")
    monkeypatch.setenv("QPG_ARCHIVE_DIR", str(tmp_path / "archive"))
    token = links.token(links.create(db, paper, "Ayesha"))
    c = TestClient(api.app)
    sections = plain_bp()["sections"]
    sections[0]["count"] = 12
    r = c.post(f"/r/{token}/api/layout", json={"sections": sections})
    assert r.status_code == 200, r.text
    assert len(r.json()["sections"][0]["items"]) == 12 and "Ayesha" in r.json()["latest"]["note"]
    assert c.post(f"/r/{token}/api/approve").status_code == 200
    assert c.post(f"/r/{token}/api/layout", json={"sections": sections}).status_code == 409
