import io

import pytest
from fastapi.testclient import TestClient

from qpg import api, editions, settings

from .conftest import bank, blueprint

pytest.importorskip("qpg.render.engine", reason="Pango/WeasyPrint not available")

def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 20), "white").save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def client(db, policy, monkeypatch, tmp_path):
    monkeypatch.setattr(editions, "default_policy", lambda: policy)
    monkeypatch.setattr("qpg.ingest.default_policy", lambda: policy)
    monkeypatch.setenv("QPG_ADMIN_KEY", "test-key")
    monkeypatch.setenv("QPG_SECRET", "test-secret")
    monkeypatch.setenv("QPG_ARCHIVE_DIR", str(tmp_path / "archive"))
    c = TestClient(api.app)
    c.headers["X-Admin-Key"] = "test-key"
    return c


def test_admin_needs_key(client):
    assert TestClient(api.app).get("/papers").status_code == 401
    assert TestClient(api.app).get("/papers", headers={"X-Admin-Key": "wrong"}).status_code == 401
    assert client.get("/papers").status_code == 200


def test_catalog_splits_a_subject_taught_in_two_languages(client):
    rec = {"class": "X", "subject": "PST", "chapter": 1, "section": "B", "type": "short", "marks": 4,
           "years_appeared": [2024]}
    client.post("/questions/import", json=[
        {**rec, "stem": "Describe the Lahore Resolution."},
        {**rec, "language": "ur", "stem": "قرارداد لاہور بیان کریں۔"},
        {**rec, "subject": "Urdu", "language": "ur", "chapter": 0, "chapter_title": "General (not from a lesson)",
         "stem": "مضمون لکھیے: میرا پسندیدہ مشغلہ"},
    ])
    x = client.get("/catalog").json()["X"]
    assert {k: (v["subject"], v["language"]) for k, v in x.items()} == {
        "PST (English)": ("PST", "en"), "PST (Urdu)": ("PST", "ur"), "Urdu": ("Urdu", "ur")}
    assert x["Urdu"]["chapters"][0]["title"].startswith("General")
    ur = client.get("/questions", params={"klass": "X", "subject": "PST", "language": "ur"}).json()
    assert ur["total"] == 1


def test_full_flow(client):
    rep = client.post("/questions/import", json=bank()).json()
    assert rep["added"] == 62 and not rep["errors"]
    assert "Physics" in client.get("/catalog").json()["XI"]

    paper = client.post("/papers", json={"blueprint": blueprint(), "seed": 11}).json()
    pid = paper["id"]
    assert paper["latest"]["pages"] <= 2
    assert [s["code"] for s in paper["sections"]] == ["A", "B", "C"]

    r = client.get(f"/papers/{pid}/review.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert client.get(f"/papers/{pid}/print.pdf").content.startswith(b"%PDF")
    assert client.get(f"/papers/{pid}/pages/1.png").content.startswith(b"\x89PNG")

    victim = paper["latest"]["selection"]["B"][0]
    swapped = client.post(f"/papers/{pid}/swap", json={"question_id": victim}).json()
    assert len(swapped["versions"]) == 2 and victim not in swapped["latest"]["selection"]["B"]

    fixed = client.patch(f"/questions/{victim}", json={"stem": "Fixed typo."}).json()
    assert fixed["stem"] == "Fixed typo."

    assert client.post(f"/papers/{pid}/approve").json()["status"] == "approved"
    other = swapped["latest"]["selection"]["B"][1]
    assert client.post(f"/papers/{pid}/swap", json={"question_id": other}).status_code == 409
    assert list((settings.archive_dir() / "XI").glob("*-print-2up.pdf"))


def test_teacher_review_link(client):
    client.post("/questions/import", json=bank())
    paper = client.post("/papers", json={"blueprint": blueprint(), "seed": 5}).json()
    pid = paper["id"]
    link = client.post(f"/papers/{pid}/links", json={"teacher": "Ayesha"}).json()
    assert link["whatsapp"].startswith("https://wa.me/?text=")
    token = link["url"].rsplit("/r/", 1)[1]
    t = TestClient(api.app)  # no admin key: the link is the only credential
    base = f"/r/{token}/api"

    assert t.get(f"/r/{token}").status_code == 200
    assert t.get(f"/r/{token[:-2]}xx/api").status_code == 404  # forged signature
    assert t.get(f"/papers/{pid}").status_code == 401  # nothing else of the admin API
    seen = t.get(base).json()
    assert seen["teacher"] == "Ayesha" and seen["id"] == pid

    # swap to a chosen replacement from the candidates
    victim = seen["latest"]["selection"]["B"][0]
    cands = t.get(f"{base}/candidates/{victim}").json()
    in_paper = {q["cluster_id"] for s in seen["sections"] for q in s["questions"]}
    assert cands and not {c["cluster_id"] for c in cands} & in_paper
    after = t.post(f"{base}/swap", json={"question_id": victim, "replacement_id": cands[0]["id"]}).json()
    assert cands[0]["id"] in after["latest"]["selection"]["B"]
    assert "Ayesha" in after["latest"]["note"]

    # fix a typo inline: logged, saved in the bank, re-rendered
    q = after["latest"]["selection"]["B"][1]
    after = t.post(f"{base}/edit", json={"question_id": q, "stem": "Define work. State its SI unit."}).json()
    assert any(x["stem"] == "Define work. State its SI unit." for x in after["sections"][1]["questions"])

    # replace with the teacher's own question
    q = after["latest"]["selection"]["C"][0]
    after = t.post(f"{base}/own", json={"question_id": q, "stem": "Explain entropy and the second law in detail."}).json()
    own = [x for x in after["sections"][2]["questions"] if x["stem"].startswith("Explain entropy")]
    assert own and own[0]["source"] == "teacher: Ayesha"

    # attach a figure
    q = after["latest"]["selection"]["B"][2]
    after = t.post(f"{base}/image", data={"question_id": q}, files={"file": ("f.png", io.BytesIO(_png()), "image/png")}).json()
    fig = next(x for x in after["sections"][1]["questions"] if x["id"] == q)["image"]
    assert fig and t.get(fig).status_code == 200
    assert t.post(f"{base}/image", data={"question_id": q},
                  files={"file": ("f.txt", io.BytesIO(b"x"), "text/plain")}).status_code == 422

    # a question outside this paper cannot be touched through the link
    assert t.post(f"{base}/edit", json={"question_id": "nope", "stem": "x"}).status_code == 422

    done = t.post(f"{base}/approve").json()
    assert done["status"] == "approved" and len(done["versions"]) == 5
    assert t.post(f"{base}/edit", json={"question_id": q, "stem": "late"}).status_code == 409

    client.delete(f"/links/{link['id']}")
    assert t.get(base).status_code == 404


def test_presets_are_valid_and_add_up_to_50():
    from qpg import presets
    from qpg.builder import Blueprint

    p = presets.from_file()
    assert {"default", "Urdu", "Sindhi", "Islamiat", "PST (English)"} <= set(p)
    for name, layout in p.items():
        bp = Blueprint.model_validate({"header": {**layout["header"], "class": "IX", "subject": "X"},
                                       "sections": presets.sections_of(layout)})
        assert bp.total_marks() == 50, name


def test_bare_address_opens_dashboard(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/admin"


def test_paper_fonts_are_served_for_phones(client):
    r = TestClient(api.app).get("/fonts/NotoNastaliqUrdu.ttf")
    assert r.status_code == 200 and r.headers["content-type"] == "font/ttf"
    assert TestClient(api.app).get("/fonts/LICENSE-OFL.txt").status_code == 404
