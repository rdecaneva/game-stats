from app.games.ti4 import TwilightImperium4


def match(date, seats):
    return {
        "played_on": date, "details": {}, "duration_seconds": None,
        "participants": [{"player": n, "won": w, "details": {"faction": f}} for n, f, w in seats],
    }


MATCHES = [
    match("2024-03-09", [("Ann", "The Arborec", False), ("Ben", "The Nomad", True)]),
    match("2025-01-26", [("Ann", "The Nomad", True), ("Ben", "The Arborec", False)]),
]


def tables():
    return {t.title: t for t in TwilightImperium4().stats(MATCHES)}


def test_summary_counts_games_players_factions_and_top_winner():
    summary = dict(TwilightImperium4().summary(MATCHES))
    assert summary["Games played"] == "2"
    assert summary["Players"] == "2"
    assert summary["Factions used"] == "2"
    most = summary["Most wins"]
    assert isinstance(most, tuple) and most[0] == "1 win · tied" or most.endswith("(1)")  # one leader, or a tie lists every name


def test_faction_table_shows_share_of_games_and_win_rate():
    rows = {r[0]: r for r in tables()["Factions"].rows}
    assert rows["The Nomad"] == ["The Nomad", 2, "100%", 2, "100%"]
    assert rows["The Arborec"] == ["The Arborec", 2, "100%", 0, "0%"]


def test_winners_and_years_are_listed_newest_first():
    t = tables()
    assert t["Winners"].rows == [["Ann", "The Nomad", "2025-01-26"], ["Ben", "The Nomad", "2024-03-09"]]
    assert t["By year"].rows == [["2025", 1, 1], ["2024", 1, 1]]


def test_edition_table_hidden_until_an_edition_is_recorded():
    assert "By edition" not in tables()


# ---- Orbit import ------------------------------------------------------------

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app

TOKEN = "orbit-test-token"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("ORBIT_IMPORT_TOKEN", TOKEN)
    with TestClient(app) as c:
        yield c


def payload(**over):
    data = {
        "orbitGameId": "game-1", "name": "Friday", "playedOn": "2026-12-12", "durationSeconds": 3600 * 8,
        "rounds": 5, "target": 10,
        "cards": ["Leadership", "Diplomacy", "Politics"],
        "game": {"mostPickedCard": {"card": 1, "name": "Leadership", "times": 3}, "leadChanges": 2},
        "players": [
            {"name": "Ann Ax", "faction": "The Nomad", "score": 10, "won": True,
             "stats": {"pickCounts": {"1": 3}, "turns": 20, "passes": 5, "averageTurnMs": 90000,
                       "roundsAsSpeaker": 2, "vpGained": 12, "vpLost": 2, "technologiesGained": 4,
                       "vpBySource": [{"label": "Public objectives", "points": 6}]}},
            {"name": "Ben Bee", "faction": "The Arborec", "score": 7, "won": False,
             "stats": {"pickCounts": {"2": 2, "3": 1}, "turns": 18, "passes": 5, "averageTurnMs": 60000}},
        ],
    }
    data.update(over)
    return data


def post(client, body, token=TOKEN):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/api/import/orbit", json=body, headers=headers)


def test_import_needs_the_token(client):
    assert post(client, payload(), token=None).status_code == 401
    assert post(client, payload(), token="wrong").status_code == 401


def test_import_unconfigured_is_unavailable(client, monkeypatch):
    monkeypatch.delenv("ORBIT_IMPORT_TOKEN")
    assert post(client, payload()).status_code == 503


def test_import_creates_the_match_with_players_and_orbit_stats(client):
    r = post(client, payload())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is True
    assert sorted(body["created_players"]) == ["Ann Ax", "Ben Bee"]
    match = db.load_matches("ti4")[0]
    assert match["duration_seconds"] == 3600 * 8
    ann = next(p for p in match["participants"] if p["player"] == "Ann Ax")
    assert ann["won"] and ann["score"] == 10 and ann["details"] == {"faction": "The Nomad"}
    assert match["orbit"]["players"]["Ann Ax"]["pickNames"] == {"Leadership": 3}
    assert match["orbit"]["players"]["Ben Bee"]["averageTurnLabel"] == "1m"


def test_sending_twice_does_not_duplicate(client):
    post(client, payload())
    r = post(client, payload(rounds=6))
    assert r.json()["created"] is False
    assert len(db.load_matches("ti4")) == 1
    assert db.load_matches("ti4")[0]["orbit"]["rounds"] == 6


def test_existing_player_is_linked_not_duplicated(client):
    pid = db.create_unlinked_player("Ann Ax")
    body = post(client, payload()).json()
    assert body["linked"] == ["Ann Ax"] and body["created_players"] == ["Ben Bee"]
    assert db.load_matches("ti4")[0]["participants"][0]["player_id"] == pid


def test_orbit_stats_survive_editing_the_match(client):
    from .conftest import sign_in
    mid = post(client, payload()).json()["match_id"]
    admin = db.create_unlinked_player("Admin Person")
    db.set_admin(admin, True)
    sign_in(client, admin)
    r = client.post(f"/games/ti4/matches/{mid}/edit", data={
        "played_on": "2026-12-12", "edition": "Base game", "player_0_name": "Ann Ax", "player_0_winner": "1", "player_1_name": "Ben Bee",
    }, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert db.load_matches("ti4")[0]["orbit"]["players"]["Ann Ax"]["turns"] == 20
    assert "Orbit statistics" in client.get(f"/games/ti4/matches/{mid}").text


def test_bad_payloads_are_rejected(client):
    assert post(client, payload(players=[])).status_code == 422
    assert post(client, payload(playedOn="yesterday")).status_code == 422
    assert post(client, payload(orbitGameId="")).status_code == 422


def test_ti4_page_shows_orbit_tables(client):
    from .conftest import sign_in
    post(client, payload())
    sign_in(client, db.list_players()[0]["id"])
    html = client.get("/games/ti4").text
    assert "Strategy cards" in html and "Leadership" in html and "Victory points by source" in html


def test_orbit_player_table_shows_average_turn_to_the_second_and_total_time():
    match = {"id": 1, "orbit": {"players": {"Cam": {"turns": 43, "averageTurnMs": 193000, "totalTimeMs": 8308000}}},
             "participants": [{"player": "Cam", "won": False, "details": {}}], "details": {}, "played_on": "2026-01-01"}
    table = next(t for t in TwilightImperium4().stats([match]) if t.title.startswith("Orbit player stats"))
    row = table.rows[0]
    assert "Total time" in table.headers
    assert row[table.headers.index("Avg turn")] == "3m 13s"
    assert row[table.headers.index("Total time")] == "2h 18m"
