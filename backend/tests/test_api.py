import pytest
from fastapi.testclient import TestClient

from qpg import api, editions

from .conftest import bank, blueprint

pytest.importorskip("qpg.render.engine", reason="Pango/WeasyPrint not available")


@pytest.fixture
def client(db, policy, monkeypatch):
    monkeypatch.setattr(editions, "default_policy", lambda: policy)
    monkeypatch.setattr("qpg.ingest.default_policy", lambda: policy)
    return TestClient(api.app)


def test_full_flow(client):
    rep = client.post("/questions/import", json=bank()).json()
    assert rep["added"] == 62 and not rep["errors"]

    paper = client.post("/papers", json={"blueprint": blueprint(), "seed": 11}).json()
    pid = paper["id"]
    assert paper["latest"]["pages"] <= 2

    r = client.get(f"/papers/{pid}/review.pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert client.get(f"/papers/{pid}/print.pdf").content.startswith(b"%PDF")

    victim = paper["latest"]["selection"]["B"][0]
    swapped = client.post(f"/papers/{pid}/swap", json={"question_id": victim}).json()
    assert swapped["versions"] == 2 and victim not in swapped["latest"]["selection"]["B"]

    fixed = client.patch(f"/questions/{victim}", json={"stem": "Fixed typo."}).json()
    assert fixed["stem"] == "Fixed typo."

    assert client.post(f"/papers/{pid}/approve").json()["status"] == "approved"
    other = swapped["latest"]["selection"]["B"][1]
    assert client.post(f"/papers/{pid}/swap", json={"question_id": other}).status_code == 409
