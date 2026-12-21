import json

import pytest

from qpg.ingest import import_records
from qpg.models import Question
from qpg.sources import assemble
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


# --- exercise locator (rules tested on real OCR snippets from the XI Chemistry book) ---

from qpg.sources import locate  # noqa: E402

OCR = {
    7: "STOICHIOMETRY | Chapter | TeachingPeriods | Assessment | Weightage | INTRODUCTION",
    8: "1.1MOL.EANDAVOGADRO'SNUMBER | In routine work, we generally measure things",
    24: "SUMMARY | withKeyTerms | Stoichiometry is the study of quantitative relationship",
    25: "EXERCISE | MultipleChoiceQuestions | 1.Choose the correct answer | (i) | If the volume",
    26: "Short Questions | 1. Define the following: | (i) Stoichiometry",
    27: "5. Silver sulphide (AgzS) is an anti microbial agent. In an experiment 24.8g",
    28: "ATOMIC | Chapter | STRUCTURE | TeachingPeriods | Assessment | Weightage | 10",
    50: "Example2.4 | Write the electronie configuration of the following. | (a)S (Z=16) (b) Na* (c) Cr",
    131: "(a) | (b) | (c) | (d) | (e) | Flg 6.4: (a) (b) (c) planes of symmetry",
    107: "Real gas is that which obey van der Waal equation. It reaches to ideal behavior",
    108: "(vii) Which one of the following statement is incorrect about the gas molecules? | (a) They "
         "have large spaces | (b) They possess kinetic energy | (c) They move",
    109: "NumericalQuestions | Gorakh hill station is coldest area of Sindh province",
    110: "STATEOFMATTERII: | Chapter | LIQUIDS | Weightage | INTRODUCTION | TeachingPeriods",
    265: "Short Questions | Define the following: | Primary and secondary cell",
    266: "MCQSANSWERKEYS | MCQs No. | Chap# | (i) | (i) | (l) | (iv)",
    267: "APPENDIX-1 | Multiples and Submultiples of SI Units",
}


def test_locator_classifiers():
    assert locate.is_opener(OCR[7]) and locate.is_opener(OCR[110]) and not locate.is_opener(OCR[8])
    assert locate.is_exercise_start(OCR[25])
    assert locate.is_exercise_page(OCR[108]) and locate.is_exercise_page(OCR[109])
    assert not locate.is_exercise_page(OCR[50]), "worked example is not an exercise"
    assert not locate.is_exercise_page(OCR[131]), "figure labels are not an exercise"
    assert locate.is_back_matter(OCR[266]) and locate.is_back_matter(OCR[267])


def test_locator_plan_runs_and_chapters():
    p = locate.plan(OCR)
    assert p.openers == [7, 28, 110]
    assert [25, 26, 27] == [n for n in p.pages if n < 28]
    assert 107 in p.pages, "page before an exercise found without its banner is included"
    assert 50 not in p.pages and 131 not in p.pages and 266 not in p.pages and 267 not in p.pages
    assert p.chapter_of[25] == 1 and p.chapter_of[108] == 2


# Real snippets from other books, one per rule added after the first full run.
OTHER = {
    "misread_banner": "18 | ENERCISE | A.ENCIRCLETHECORRECTANSWER: | 1. | To \"bake a cake\" is an example of:",
    "layout_opener": "5 | 1 | PROBLEM | 1 | Unit | SOLVINGAND",
    "contents": "CONTENTS | PAGE NO. | CHAPTERNAME | CHAPTER | 01 | 01 | Biological Molecules",
    "body_with_intro": "Unit-16 First Law of Thermodynamies | Introduction: | In this unit, we explore",
    "numbered_mcq": "Unit-15 Moleeular Theory of Gases | 4.The Avogadro's number is the number of molecules in: "
                    "| (a) One mole of a substance | (b) One kg of a substance | (c) one gram | (d) one litre",
    "instruction_not_back_matter": "Unit5:Applications andImpactsof Computing | 3.Provideshort answers to "
                                   "thefollowingquestions.",
    "lettered_section": "B.Identify and classify the following irdbligations and rights: | Abiding by law",
}


def test_locator_rules_from_other_books():
    assert locate.is_exercise_start(OTHER["misread_banner"])
    assert locate.is_opener(OTHER["layout_opener"]) and locate.opener_number(OTHER["layout_opener"]) == 1
    assert not locate.is_opener(OTHER["contents"])
    assert locate.is_exercise_page(OTHER["numbered_mcq"])
    assert not locate.is_back_matter(OTHER["instruction_not_back_matter"])
    assert locate.is_exercise_page(OTHER["instruction_not_back_matter"])
    assert locate.is_exercise_page(OTHER["lettered_section"])
    assert locate.header_chapter("Chapterl | BiologicalMolecules | text") == 1
    assert locate.header_chapter("Unit-I5 Molecular Theory of Gases | text") == 15
    assert locate.header_chapter("Unit I:Pbysics and Measurements | text") == 1
    assert locate.header_chapter("Unit Name | Weightage") is None


def test_locator_running_header_numbers_and_lead_in():
    texts = {
        5: "15 | Unit | MolecularTheoryof Gases | TencbingPeriods | 07",
        6: OTHER["body_with_intro"].replace("16", "15"),
        16: "Unit-15 Molecular Theory of Gases | SUMMARY | Temperature is a measure",
        17: "Unit-15 Molecular Theory of Gases | CONCEPT | MAP | Temperature scales",
        18: OTHER["numbered_mcq"],
    }
    p = locate.plan(texts)
    assert p.openers == [5], "a body page repeating the chapter number is not an opener"
    assert p.pages == [17, 18] and p.chapter_of[18] == 15, "chapter from the running header"


def test_handoff_export_and_validate(tmp_path, monkeypatch):
    import pypdfium2 as pdfium

    from qpg.sources import handoff

    monkeypatch.setattr("qpg.sources.registry.DATA_DIR", tmp_path)
    monkeypatch.setattr(handoff, "HANDOFF_DIR", tmp_path / "handoff")
    s = Source("past-XI", "past_paper", "XI", drive_id="x")
    s.pdf.parent.mkdir(parents=True)
    doc = pdfium.PdfDocument.new()
    for _ in range(2):
        doc.new_page(595, 842)
    doc.save(str(s.pdf))
    doc.close()

    assert handoff.export(s) == 2
    manifest = json.loads((tmp_path / "handoff" / "past-XI" / "manifest.json").read_text())
    assert [p["page"] for p in manifest["pages"]] == [1, 2] and manifest["kind"] == "past_paper"
    assert (tmp_path / "handoff" / "past-XI" / "p0001.jpg").exists()
    assert "subject_in_header" in (tmp_path / "handoff" / "INSTRUCTIONS.md").read_text(encoding="utf-8")

    (s.extracted_dir / "p0001.json").write_text(json.dumps({"subject_in_header": "", "items": []}))
    (s.extracted_dir / "p0002.json").write_text("not json")
    problems = handoff.validate(s)
    assert len(problems) == 1 and "p0002" in problems[0]
    assert handoff.export(s) == 1, "pages with results are not exported again"


# --- contents pages and the chapter list ---

def test_contents_pages_with_and_without_heading():
    with_heading = {
        3: "CONTENTS | UNITNO. | UNIT NAME | PAGENO.",
        4: "PREFACE | The century we have stepped in, is the century of Physics.",
        5: "Unit-1 | Physical Quantities | Students Learning Outcomes",
    }
    assert locate.contents_pages(with_heading) == [3]
    no_heading = {  # XI English: four pages, no "Contents" word
        3: "Preface | It is a matter of great pleasure that the Sindh Textbook Board",
        4: "No. | Description | Page | No. | UNIT-1DEMOCRATICCITIZENSHIP | 1.1 | Reading Comprehension: | 2 | 1.2",
        5: "UNIT-4TECHNOLOGYSMART&TECH-SAVVY | 54 | 4.1 | Reading Comprehension: | 55 | 4.2",
        6: "7.3 | OralCommunication: | Effective Presentation | 117 | 7.4 | 118",
        7: "Section-B:Poetry | Poem | Title | P.No. | Introduction | 177 | 1 | The Character | 185 | 2",
        8: "Unit | DEMOCRATICCITIZENSHIP | 1 | WhatwillIlearn? | 1.1Reading Comprehension",
    }
    assert locate.contents_pages(no_heading) == [4, 5, 6, 7]
    assert locate.contents_pages({30: "CONTENTS | late in the book"}) == []


def test_chapters_collect_and_fill(tmp_path, monkeypatch):
    from qpg.sources import chapters

    monkeypatch.setattr("qpg.sources.registry.DATA_DIR", tmp_path)
    s = Source("book-XI-Chemistry", "book", "XI", subject="Chemistry", stbb_id=206)
    s.extracted_dir.mkdir(parents=True)

    def ch(n, title, page=0):
        return {"number": n, "title": title, "part": "", "start_page": page, "topics": []}

    (s.extracted_dir / "c0004.json").write_text(json.dumps(
        {"is_contents": True, "chapters": [ch(1, "Stoichiometry", 1), ch(2, "Atomic  Structure", 28)]}))
    (s.extracted_dir / "c0005.json").write_text(json.dumps(
        {"is_contents": True, "chapters": [ch(2, "Atomic Structure", 28), ch(3, "Theories of Covalent Bonding")]}))
    (s.extracted_dir / "c0006.json").write_text(json.dumps({"is_contents": False, "chapters": []}))

    out = tmp_path / "chapters.yaml"
    table = chapters.collect([s], out)
    assert [c["title"] for c in table["XI"]["Chemistry"]] == [
        "Stoichiometry", "Atomic Structure", "Theories of Covalent Bonding"]
    assert chapters.load(out) == table

    recs = [{"class": "XI", "subject": "Chemistry", "chapter": 2, "chapter_title": None},
            {"class": "XI", "subject": "Chemistry", "chapter": 1, "chapter_title": "STOICHIOMETRY"},
            {"class": "XI", "subject": "Chemistry", "chapter": 1, "chapter_title": "BASIC CONCEPTS OF IT"},
            {"class": "XI", "subject": "Physics", "chapter": 9, "chapter_title": "CAPACITORS"}]
    check = chapters.reconcile(recs, table)
    assert check == {"matched": 2, "flagged": 1}
    assert recs[0]["chapter_title"] == "Atomic Structure" and recs[1]["chapter_title"] == "Stoichiometry"
    assert recs[2]["needs_review"] and "needs_review" not in recs[3], "no chapter list: left alone"


def test_reconcile_moves_lessons_to_units():
    from qpg.sources import chapters

    table = {"XI": {"English": [
        {"number": 1, "title": "Democratic Citizenship",
         "topics": ["1.1 Reading Comprehension: Quaid on 11th August, 1947", "1.2 Writing: Letters"]},
        {"number": 12, "title": "The Character of a Happy Life", "printed": 1, "topics": []},
        {"number": 14, "title": "Ozymandias", "printed": 3, "topics": []}]}}
    recs = [{"class": "XI", "subject": "English", "chapter": 1, "chapter_title": "QUAID ON 11^{TH} AUGUST, 1947"},
            {"class": "XI", "subject": "English", "chapter": 3, "chapter_title": "OZYMANDIAS"}]
    assert chapters.reconcile(recs, table) == {"moved": 2}
    assert (recs[0]["chapter"], recs[1]["chapter"]) == (1, 14)


def test_handoff_exports_contents_pages(tmp_path, monkeypatch):
    import pypdfium2 as pdfium

    from qpg.sources import handoff

    monkeypatch.setattr("qpg.sources.registry.DATA_DIR", tmp_path)
    monkeypatch.setattr(handoff, "HANDOFF_DIR", tmp_path / "handoff")
    monkeypatch.setattr(locate, "DATA_DIR", tmp_path)
    s = Source("book-XI-Chemistry", "book", "XI", subject="Chemistry", stbb_id=206)
    s.pdf.parent.mkdir(parents=True)
    doc = pdfium.PdfDocument.new()
    for _ in range(6):
        doc.new_page(595, 842)
    doc.save(str(s.pdf))
    doc.close()
    plan = locate.ExercisePlan(pages=[5, 6], chapter_of={5: 1, 6: 1}, openers=[], starts=[5], contents=[2, 3])
    path = locate.plan_path(s)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(plan.as_dict()))

    assert handoff.export(s) == 4
    folder = tmp_path / "handoff" / s.key
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["contents_pages"] == [2, 3] and (folder / "c0002.jpg").exists()
    assert "is_contents" in (tmp_path / "handoff" / "INSTRUCTIONS.md").read_text(encoding="utf-8")

    (s.extracted_dir / "c0002.json").write_text(json.dumps({"is_contents": True, "chapters": [{"number": 1}]}))
    problems = handoff.validate(s)
    assert len(problems) == 1 and "c0002" in problems[0] and "title" in problems[0]
    (s.extracted_dir / "c0002.json").write_text(json.dumps({"is_contents": True, "chapters": []}))
    assert handoff.export(s) == 3 and not (folder / "c0002.jpg").exists()


def test_locator_end_matter_and_option_styles():
    assert locate.is_end_matter("ANSWERS | Exercise 1.1 | (ij) 1 | (i) -1")
    assert locate.is_end_matter("Teacher Guide | Topic Breakdown&Suggested Time:")
    assert not locate.is_end_matter("Unit5:Applications | 3.Provideshort answers to thefollowingquestions.")
    texts = {
        10: "Unit 2 | Exercise | 1. Choose the correct answer | (a) one | (b) two | (c) three",
        11: "ANSWERS | Exercise 1.1 | (i) 1 | (ii) -1",
        12: "Exercise 2.1 | (i) 4 | (ii) 3",  # answer key pages restating exercise numbers
    }
    assert locate.plan(texts).pages == [10]
    assert locate.is_exercise_page("Unit 19: | Atomic Structure | 5. The maximum mass of an atom is in: "
                                   "| a)nucleus | b) | neutrons | c)protons | d) | electrons")
    assert locate.is_exercise_page("viii) | 'break' statement is used with | a. if | b. switch | c. for | d. while")
    assert not locate.is_exercise_page("Unit 10: | Step 1: Write down the known quantities | (a)v=4 | i.T=? "
                                       "| ii.f=? | (b)A=? | (c) x")
    assert locate.is_opener("Unit - 11 | Sound | StudentsLearning Outeomes(SLOs) | Shah Jahan Masjid")


def test_chapters_renumber_offset_and_refine(tmp_path, monkeypatch):
    from qpg.sources import chapters

    monkeypatch.setattr("qpg.sources.registry.DATA_DIR", tmp_path)
    s = Source("book-XI-English", "book", "XI", subject="English", stbb_id=203)
    s.extracted_dir.mkdir(parents=True)

    def ch(n, title, page, part=""):
        return {"number": n, "title": title, "part": part, "start_page": page, "topics": []}

    (s.extracted_dir / "c0004.json").write_text(json.dumps({"is_contents": True, "chapters": [
        ch(1, "Democratic Citizenship", 1, "Prose"), ch(2, "Preservation of Nature", 17, "Prose"),
        ch(1, "Ozymandias", 30, "Poetry"), ch(2, "Lucy Gray", 34, "Poetry")]}))
    chs = chapters.book_chapters(s)
    assert [(c["number"], c.get("printed")) for c in chs] == [(1, 1), (2, 2), (3, 1), (4, 2)]

    # PDF page = printed + 7: titles seen at the top of PDF pages 8, 24, 37.
    texts = {n: "running text" for n in range(1, 45)}
    texts.update({8: "Unit | DEMOCRATIC CITIZENSHIP | 1", 24: "PRESERVATION OF NATURE | Unit 2",
                  37: "OZYMANDIAS | Percy Bysshe Shelley"})
    assert chapters.page_offset(chs, texts, openers=[]) == 7
    assert chapters.page_chapters(chs, 7, [20, 23, 24, 40, 41]) == {20: 1, 23: 1, 24: 2, 40: 3, 41: 4}

    plan = locate.ExercisePlan(pages=[22, 23], chapter_of={22: 1, 23: 1})
    assert chapters.refine(plan, chs, texts) == 7
    # chapters 2 and 3 had no exercise pages: their last two pages are added
    assert plan.pages == [22, 23, 35, 36, 39, 40]
    assert plan.chapter_of == {22: 1, 23: 1, 35: 2, 36: 2, 39: 3, 40: 3}


def test_pack_and_unpack_round_trip(tmp_path, monkeypatch):
    import zipfile

    import pypdfium2 as pdfium

    from qpg.sources import handoff, packs
    from qpg.sources.registry import Registry

    monkeypatch.setattr("qpg.sources.registry.DATA_DIR", tmp_path)
    monkeypatch.setattr(handoff, "HANDOFF_DIR", tmp_path / "handoff")
    monkeypatch.setattr(packs, "PACKS_DIR", tmp_path / "packs")
    s = Source("past-XI", "past_paper", "XI", drive_id="x")
    s.pdf.parent.mkdir(parents=True)
    doc = pdfium.PdfDocument.new()
    for _ in range(3):
        doc.new_page(595, 842)
    doc.save(str(s.pdf))
    doc.close()
    handoff.export(s)

    zips = packs.pack([s], "test", size=2)
    assert [z.name for z in zips] == ["test-001.zip", "test-002.zip"]
    with zipfile.ZipFile(zips[0]) as z:
        names = sorted(z.namelist())
        assert names == ["INSTRUCTIONS.md", "manifest.json", "past-XI__p0001.jpg", "past-XI__p0002.jpg"]
        assert json.loads(z.read("manifest.json"))["past-XI__p0001"]["kind"] == "past_paper"
        assert "subject_in_header" in z.read("INSTRUCTIONS.md").decode()

    # What a chat tool sends back: one good file (in a folder, with a Markdown fence), one broken.
    reply = tmp_path / "reply.zip"
    with zipfile.ZipFile(reply, "w") as z:
        z.writestr("results/past-XI__p0001.json", '```json\n{"subject_in_header": "PHYSICS", "items": []}\n```')
        z.writestr("past-XI__p0002.json", '{"items": []}')
        z.writestr("notes.txt", "done")
    rep = packs.unpack([reply], Registry(2022, {"past-XI": s}))
    assert rep.saved == ["past-XI/p0001.json"]
    assert len(rep.problems) == 1 and "p0002" in rep.problems[0]
    assert json.loads((s.extracted_dir / "p0001.json").read_text())["subject_in_header"] == "PHYSICS"

    assert [z.name for z in packs.pack([s], "test", size=2)] == ["test-001.zip"], "done pages are not packed again"


def test_urdu_medium_section_after_english_one_keeps_its_language(src):
    # English-medium PST, then Urdu-medium PST: same subject, but a new section in Urdu.
    write_pages(src, [chapter(1, "Ideology"), section("B"), entry(2024, q("Define ideology of Pakistan."))],
                header="PAKISTAN STUDIES")
    (src.extracted_dir / "p0002.json").write_text(json.dumps({"subject_in_header": "مطالعہ پاکستان", "items": [
        chapter(1, "نظریہ پاکستان"), section("B"), entry(2024, q("نظریہ پاکستان کی تعریف کیجئے۔"))]}),
        encoding="utf-8")
    rep = assemble.past_paper(src, 2, 2022)
    assert [(r["subject"], r["language"]) for r in rep.records] == [("PST", "en"), ("PST", "ur")]
    assert assemble.subject_and_language("اُردو (لازمی)") == ("Urdu", "ur")
    assert assemble.subject_and_language("سنڌي") == ("Sindhi", "sd")


def test_language_books_start_with_an_index_round(tmp_path, monkeypatch):
    from qpg.sources import handoff

    p = locate.index_round(150)
    assert p.pages == [] and p.contents == list(range(1, 13)) and p.probes == [45, 75, 105]
    s = Source("book-IX-Urdu", "book", "IX", subject="Urdu", language="ur")
    for name, text, ok in [("n0045.json", '{"printed_page_number": 41}', True),
                           ("n0045.json", '{"printed_page_number": "41"}', False),
                           ("n0045.json", '{}', False)]:
        assert (handoff.check(s, name, text) == []) is ok


def test_printed_to_pdf_offsets_shifts_and_spreads():
    assert locate.printed_to_pdf([(41, 46)])(100) == 105  # plain offset
    shifted = locate.printed_to_pdf([(58, 58), (96, 96), (134, 136)])  # a shift partway through
    assert shifted(80) == 80 and shifted(115) == 116 and shifted(150) == 152 and shifted(20) == 20
    spread = locate.printed_to_pdf([(62, 32), (105, 54), (148, 76)])  # two printed pages per PDF page
    assert spread(19) == 10 and spread(183) == 94


def test_lesson_round_takes_each_lessons_last_two_pages():
    lessons = [{"number": 1, "title": "a", "start_page": 10}, {"number": 2, "title": "b", "start_page": 16},
               {"number": 3, "title": "c", "start_page": 20}]
    p = locate.lesson_round(30, lessons, [(20, 22), (40, 42)], locate.index_round(30))
    assert p.chapter_of == {16: 1, 17: 1, 20: 2, 21: 2, 29: 3, 30: 3}
    assert p.contents == list(range(1, 13)) and p.probes == [9, 15, 21]


def test_fill_round_reaches_missed_exercises(tmp_path, monkeypatch):
    monkeypatch.setattr("qpg.sources.registry.DATA_DIR", tmp_path)
    s = Source("book-XII-Urdu", "book", "XII", subject="Urdu", language="ur")
    lessons = [{"number": 1, "title": "a", "start_page": 10}, {"number": 2, "title": "b", "start_page": 16},
               {"number": 3, "title": "c", "start_page": 20}, {"number": 4, "title": "d", "start_page": 25}]
    samples = [(20, 20), (40, 40)]
    plan = locate.lesson_round(30, lessons, samples, locate.index_round(30))
    assert plan.pages == [14, 15, 18, 19, 23, 24, 29, 30]
    s.extracted_dir.mkdir(parents=True)

    def page(n, kind, *items):
        (s.extracted_dir / f"p{n:04d}.json").write_text(json.dumps(
            {"page_kind": kind, "chapter_number": 0, "chapter_title": "", "items": list(items)}), encoding="utf-8")

    item = {"type": "short", "stem": "x", "options": [], "needs_figure": False, "continues_previous_page": False}
    page(14, "other"); page(15, "exercise", item)                                     # lesson 1: fine
    page(18, "exercise", {**item, "continues_previous_page": True}); page(19, "exercise", item)  # lesson 2: began earlier
    page(23, "other"); page(24, "other")                                              # lesson 3: no questions
    filled = locate.fill_round(s, plan, lessons, samples, 30)                         # lesson 4: not back yet
    assert set(filled.pages) - set(plan.pages) == {17, 20, 21, 22}
    assert filled.chapter_of[17] == 2 and filled.chapter_of[20] == 3


def test_place_language_questions_on_lessons(tmp_path, monkeypatch):
    from qpg.sources import place
    from qpg.sources.registry import Registry

    monkeypatch.setattr(place, "DATA_DIR", tmp_path)
    book = Source("book-XII-Urdu", "book", "XII", subject="Urdu", language="ur")
    (tmp_path / "records").mkdir()
    (tmp_path / "records" / "book-XII-Urdu.json").write_text(json.dumps([
        {"chapter": 2, "stem": "شہزادہ مہران میں کون کون سی خوبیاں تھیں اور وہ کیوں مشہور تھا؟"}]), encoding="utf-8")
    table = {"XII": {"Urdu": [{"number": 1, "title": "قحط الرجال"}, {"number": 2, "title": "آبِ حیات"},
                              {"number": 3, "title": "غزل"}]}}
    rec = lambda stem: {"class": "XII", "subject": "Urdu", "language": "ur", "chapter": None, "stem": stem}
    named, similar, general = (rec("(قحط الرجال) مردم شناسی کا کیا مطلب ہے؟"),
                               rec("شہزادہ مہران میں کون کون سی خوبیاں تھیں؟"),
                               rec("اپنے دوست کے نام ایک خط لکھیے۔"))
    out = place.place([named, similar, general], Registry(2022, {book.key: book}), table)
    assert (named["chapter"], similar["chapter"], general["chapter"]) == (1, 2, 0)
    assert out == {"placed": 2, "general": 1} and general["chapter_title"] == place.GENERAL_TITLE


def test_tunnel_log_lines():
    from qpg.tunnel import parse_line

    assert parse_line('2026-12-21T13:05:20Z INF |  https://mention-travels-leave-cover.trycloudflare.com  |') == (
        "url", "https://mention-travels-leave-cover.trycloudflare.com")
    err = ('2026-12-21T13:05:20Z ERR Error unmarshaling QuickTunnel response: failed to request quick Tunnel: '
           'Post "https://api.trycloudflare.com/tunnel": context deadline exceeded')
    assert parse_line(err)[0] == "error"
    assert parse_line('INF Requesting new quick Tunnel on trycloudflare.com...') is None
