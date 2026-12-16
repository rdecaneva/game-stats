import pytest
from fastapi.testclient import TestClient

from app.main import app

AUTH = {"authorization": "Bearer botc-secret"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("BOTC_IMPORT_TOKEN", "botc-secret")
    monkeypatch.setenv("STATS_API_TOKEN", "read-secret")
    with TestClient(app) as c:
        yield c


def game(**over):
    names = ["Ann", "Bob", "Cy", "Dee", "Eve"]
    sides = ["good", "good", "good", "evil", "evil"]
    g = {"gameId": "ROOM-1", "playedOn": "2026-12-01", "winner": "good", "script": "trouble brewing", "durationSeconds": 5400,
         "storyteller": {"name": "Sam"},
         "players": [{"name": n, "character": c, "alignment": s} for n, c, s in zip(names, ["Empath", "Monk", "Chef", "Poisoner", "Imp"], sides)]}
    g.update(over)
    return g


def post(client, payload, query=""):
    return client.post("/api/import/botc" + query, json=payload, headers=AUTH)


def test_needs_the_token(client, monkeypatch):
    assert client.post("/api/import/botc", json=game()).status_code == 401
    monkeypatch.delenv("BOTC_IMPORT_TOKEN")
    assert post(client, game()).status_code == 503


def test_creates_a_match_with_winners_by_side(client):
    r = post(client, game()); assert r.status_code == 200, r.text
    assert r.json()["created"] is True
    m = client.get(f"/api/v1/matches/{r.json()['match_id']}", headers={"authorization": "Bearer read-secret"}).json()
    assert m["game"] == "botc" and m["details"]["winner"] == "Good" and m["details"]["script"] == "Trouble Brewing"
    won = {p["player"]: p["won"] for p in m["participants"]}
    assert won["Ann"] and won["Cy"] and not won["Dee"] and not won["Eve"]
    st = next(p for p in m["participants"] if p["player"] == "Sam")
    assert st["is_player"] is False and st["won"] is False


def test_is_idempotent_and_corrects_the_winner(client):
    first = post(client, game()).json()["match_id"]
    again = post(client, game(winner="evil")); assert again.json()["match_id"] == first and again.json()["created"] is False
    listing = client.get("/api/v1/matches?game=botc", headers={"authorization": "Bearer read-secret"}).json()
    assert listing["total"] == 1 and listing["matches"][0]["details"]["winner"] == "Evil"


def test_dry_run_writes_nothing(client):
    assert post(client, game(), "?dry_run=1").json()["dry_run"] is True
    assert client.get("/api/v1/matches?game=botc", headers={"authorization": "Bearer read-secret"}).json()["total"] == 0


@pytest.mark.parametrize("bad", [{"gameId": ""}, {"winner": "draw"}, {"playedOn": "x"}, {"players": []}])
def test_rejects_bad_payloads(client, bad):
    assert post(client, game(**bad)).status_code == 422


def test_records_the_script_name_and_author(client):
    r = post(client, game(scriptName="Friday Night", scriptAuthor="Ann"))
    m = client.get(f"/api/v1/matches/{r.json()['match_id']}", headers={"authorization": "Bearer read-secret"}).json()
    assert m["details"]["script_name"] == "Friday Night" and m["details"]["script_author"] == "Ann"
    assert m["details"]["script"] == "Trouble Brewing"  # the category is kept alongside


def test_script_name_is_optional(client):
    r = post(client, game())
    m = client.get(f"/api/v1/matches/{r.json()['match_id']}", headers={"authorization": "Bearer read-secret"}).json()
    assert "script_name" not in m["details"]
