import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app

AUTH = {"authorization": "Bearer tabletop-secret"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("MTG_TABLETOP_IMPORT_TOKEN", "tabletop-secret")
    with TestClient(app) as c:
        yield c


def game(**over):
    g = {"tabletopId": "g1", "playedOn": "2026-12-01", "format": "commander", "turns": 7, "durationSeconds": 2400,
         "players": [
             {"name": "Ry", "firstName": "Ryan", "lastName": "D", "email": "ryan@example.com", "deck": "Krenko", "result": "won"},
             {"name": "Al", "firstName": "Alex", "lastName": "G", "email": "alex@example.com", "deck": "Eggman", "result": "lost"},
         ]}
    g.update(over)
    return g


def post(client, payload, query=""):
    return client.post("/api/import/mtg-tabletop" + query, json=payload, headers=AUTH)


def test_needs_the_token(client, monkeypatch):
    assert client.post("/api/import/mtg-tabletop", json=game()).status_code == 401
    assert client.post("/api/import/mtg-tabletop", json=game(), headers={"authorization": "Bearer nope"}).status_code == 401
    monkeypatch.delenv("MTG_TABLETOP_IMPORT_TOKEN")
    assert post(client, game()).status_code == 503


def test_creates_a_match_and_adds_unmatched_players(client):
    r = post(client, game())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] and sorted(body["created_players"]) == ["Alex G", "Ryan D"]
    (m,) = db.load_matches("mtg")
    assert m["details"]["format"] == "Commander" and m["details"]["turns"] == 7 and m["duration_seconds"] == 2400
    assert {p["label"] or p["player"]: (p["won"], p["details"].get("deck")) for p in m["participants"]} == {
        "Ryan D": (True, "Krenko"), "Alex G": (False, "Eggman")}
    assert db.player_ids_by_email("RYAN@example.com")  # stored with the email, so decanID sign-in will link to it


def test_links_existing_players_by_email_then_name(client):
    ryan = db.create_player_with_email("Ryan", "de'Caneva", "ryan@example.com")
    alex = db.create_unlinked_player("Alex G")
    body = post(client, game()).json()
    assert sorted(body["linked"]) == ["Alex G", "Ryan D"] and body["created_players"] == []
    (m,) = db.load_matches("mtg")
    assert {p["player_id"] for p in m["participants"]} == {ryan, alex}


def test_sending_a_game_again_corrects_it_instead_of_duplicating(client):
    first = post(client, game()).json()["match_id"]
    flipped = game(players=[{**p, "result": "lost" if p["result"] == "won" else "won"} for p in game()["players"]])
    again = post(client, flipped).json()
    assert again["match_id"] == first and again["created"] is False and again["created_players"] == []
    (m,) = db.load_matches("mtg")
    assert {p["label"] or p["player"]: p["won"] for p in m["participants"]} == {"Ryan D": False, "Alex G": True}


def test_a_game_without_a_winner_has_no_winners(client):
    post(client, game(players=[{**p, "result": "ended"} for p in game()["players"]]))
    (m,) = db.load_matches("mtg")
    assert not any(p["won"] for p in m["participants"])


def test_dry_run_writes_nothing_and_reports_the_same_night(client):
    db.insert_match("mtg", "2026-12-01", {"format": "Commander"}, [])
    body = post(client, game(), "?dry_run=1").json()
    assert body["dry_run"] and body["same_night_matches"] == 1 and sorted(body["created_players"]) == ["Alex G", "Ryan D"]
    assert len(db.load_matches("mtg")) == 1 and db.player_ids_by_email("ryan@example.com") == []


@pytest.mark.parametrize("bad", [
    {"tabletopId": ""}, {"playedOn": "yesterday"}, {"players": [{"name": "A", "result": "won"}]},
    {"players": [{"name": "A", "result": "won"}, {"name": "B", "result": "tied"}]},
])
def test_rejects_bad_payloads(client, bad):
    assert post(client, game(**bad)).status_code == 422


def test_read_write_tokens_made_on_the_admin_page_work_whatever_they_are_named(client, monkeypatch):
    monkeypatch.delenv("MTG_TABLETOP_IMPORT_TOKEN")
    assert post(client, game()).status_code == 503  # nothing configured yet
    first = db.create_api_token("MTG Tabletop", None, "write")
    second = db.create_api_token("MTG Tabletop", None, "write")  # the same label again is fine
    for token in (first, second):
        r = client.post("/api/import/mtg-tabletop", json=game(tabletopId="t-" + token[-4:]), headers={"authorization": f"Bearer {token}"})
        assert r.status_code == 200, r.text
    db.revoke_api_token(next(t["id"] for t in db.list_api_tokens() if t["prefix"] == first[:7]))
    assert client.post("/api/import/mtg-tabletop", json=game(), headers={"authorization": f"Bearer {first}"}).status_code == 401


def test_a_read_token_reads_and_a_read_write_token_reads_and_writes(client, monkeypatch):
    monkeypatch.setenv("STATS_API_TOKEN", "")
    reader, writer = db.create_api_token("a", None, "read"), db.create_api_token("b", None, "write")
    bearer = lambda t: {"authorization": f"Bearer {t}"}
    assert client.get("/api/v1/games", headers=bearer(reader)).status_code == 200
    assert client.get("/api/v1/games", headers=bearer(writer)).status_code == 200
    assert client.post("/api/import/mtg-tabletop", json=game(), headers=bearer(reader)).status_code == 401
    assert client.post("/api/import/mtg-tabletop", json=game(), headers=bearer(writer)).status_code == 200
    assert client.post("/api/import/orbit", json={}, headers=bearer(reader)).status_code == 401
    assert client.post("/api/import/orbit", json={}, headers=bearer(writer)).status_code == 422  # accepted: it is the empty game that is refused


def test_old_import_purpose_tokens_become_read_write(client):
    token = db.create_api_token("old", None, "read")
    with db.connect() as conn:
        conn.execute("UPDATE api_tokens SET scope = 'import'")
    db.init_db()
    assert db.check_api_token(token, "write")


def test_the_admin_page_can_make_a_read_write_token(client):
    from .conftest import sign_in
    admin = db.create_unlinked_player("Ad Min"); db.set_admin(admin, True); sign_in(client, admin)
    page = client.post("/admin/api-tokens", data={"name": "Anything at all", "permission": "write"})
    assert page.status_code == 200 and "Anything at all" in page.text and "Read / Write" in page.text and "Used for" not in page.text
    assert client.post("/admin/api-tokens", data={"name": "x", "permission": "bogus"}).status_code == 422
    assert [t["scope"] for t in db.list_api_tokens()] == ["write"]
