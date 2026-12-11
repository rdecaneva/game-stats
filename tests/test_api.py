import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app

AUTH = {"authorization": "Bearer secret-token"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("STATS_API_TOKEN", "secret-token")
    with TestClient(app) as c:
        db.create_unlinked_player("Ryan Test")
        yield c


def test_requires_the_token(client, monkeypatch):
    assert client.get("/api/v1/players").status_code == 401
    assert client.get("/api/v1/players", headers={"authorization": "Bearer nope"}).status_code == 401
    monkeypatch.delenv("STATS_API_TOKEN")
    assert client.get("/api/v1/players", headers=AUTH).status_code == 503


def test_players_hide_contact_details(client):
    rows = client.get("/api/v1/players", headers=AUTH).json()
    assert rows[0]["display_name"] == "Ryan Test" and rows[0]["matches"] == 0 and rows[0]["win_rate"] is None
    assert not {"email", "phone", "notes"} & set(rows[0])
    assert client.get("/api/v1/players/1", headers=AUTH).json()["games"] == []
    assert client.get("/api/v1/players/99", headers=AUTH).status_code == 404


def test_games_and_matches(client):
    assert client.get("/api/v1/games", headers=AUTH).status_code == 200
    body = client.get("/api/v1/matches?limit=9999", headers=AUTH).json()
    assert body["limit"] == 200 and body["matches"] == [] and body["total"] == 0
    assert client.get("/api/v1/matches/1", headers=AUTH).status_code == 404


def test_players_can_be_limited_to_one_game(client):
    assert client.get("/api/v1/players?game=ti4", headers=AUTH).json()[0]["matches"] == 0


def test_favourite_faction_picks_the_most_played(client):
    from app.api import _favourite_factions
    def m(f):
        return {"participants": [{"player_id": 1, "details": {"faction": f}}]}
    assert _favourite_factions([m("B"), m("A"), m("B")]) == {1: {"name": "B", "times": 2}}
    assert _favourite_factions([m("B"), m("A")]) == {1: {"name": "A", "times": 1}}
    assert _favourite_factions([{"participants": [{"player_id": 1, "details": {}}]}]) == {}


def test_admin_generates_a_token_that_works_once_shown_and_can_be_revoked(client, monkeypatch):
    from .conftest import sign_in
    monkeypatch.delenv("STATS_API_TOKEN")
    assert client.get("/api/v1/players", headers=AUTH).status_code == 503  # nothing configured yet
    sign_in(client, 1)
    assert client.post("/admin/api-tokens", data={"name": "Orbit"}).status_code == 403  # not an admin
    db.set_admin(1, True)
    page = client.post("/admin/api-tokens", data={"name": "Orbit"})
    assert page.status_code == 200 and "gs_" in page.text
    head, body = page.text.split("</title>", 1)
    assert "gs_" not in head and "Generate token" in body and '<code id="new-api-token">' in body
    token = page.text.split('id="new-api-token">')[1].split("<")[0]
    bearer = {"authorization": f"Bearer {token}"}
    assert client.get("/api/v1/players", headers=bearer).status_code == 200
    assert client.get("/api/v1/players", headers={"authorization": "Bearer gs_wrong"}).status_code == 401
    listing = client.get("/admin").text
    assert "Generate token" in listing.split("</title>", 1)[1]
    assert "Orbit" in listing and token not in listing  # only the prefix is listed afterwards
    assert db.list_api_tokens()[0]["last_used_at"]
    client.post(f"/admin/api-tokens/{db.list_api_tokens()[0]['id']}/revoke")
    assert client.get("/api/v1/players", headers=bearer).status_code == 503  # none left: the API is unconfigured again


def test_profiles_summarise_when_where_and_how_players_play(client):
    from app.api import _profiles
    def m(i, date, won, faction, place="Den", secs=3600):
        return {"id": i, "played_on": date, "played_at": None, "location": place, "duration_seconds": secs,
                "participants": [{"player_id": 1, "won": won, "details": {"faction": faction}}]}
    p = _profiles([m(1, "2025-10-01", True, "A"), m(2, "2025-10-15", True, "A"), m(3, "2026-03-02", False, "B", "Loft", 7200)])[1]
    assert p["peak_month"] == {"name": "October", "times": 2}
    assert p["favourite_location"] == {"name": "Den", "times": 2}
    assert p["best_faction"] == {"name": "A", "games": 2, "wins": 2}
    assert p["streak"] == -1 and p["longest_game_seconds"] == 7200 and p["average_duration_seconds"] == 4800
    assert p["first_played_on"] == "2025-10-01" and p["last_played_on"] == "2026-03-02"
