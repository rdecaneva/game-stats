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
