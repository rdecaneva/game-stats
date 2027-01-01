import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app

AUTH = {"authorization": "Bearer botc-secret"}
SCRIPT = {"name": "Friday", "author": "Ann", "roles": ["imp", "chef"]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("BOTC_IMPORT_TOKEN", "botc-secret")
    monkeypatch.setenv("STATS_API_TOKEN", "read-secret")
    with TestClient(app, headers=AUTH) as c:
        c.ids = [db.create_player_with_email(n, "Test", f"{n.lower()}@example.com") for n in ("Ann", "Bob", "Cy", "Dee")]
        yield c


def make(client, **over):
    ann, bob, cy, _ = client.ids
    r = client.post("/api/v1/plans", json={"player_id": ann, "planned_on": "2099-07-01", "planned_at": "20:00", "time_zone": "Europe/Paris",
                                           "invited_ids": [ann, bob], "storyteller_id": cy, "script": SCRIPT, **over})
    assert r.status_code == 200, r.text
    return r.json()


def seen(client, pid):
    return [p["id"] for p in client.get(f"/api/v1/plans?player_id={pid}&game=botc").json()["plans"]]


def test_a_read_token_is_not_enough(client):
    p = make(client)
    for headers in ({"authorization": "Bearer read-secret"}, {"authorization": ""}):
        assert client.get(f"/api/v1/plans?player_id={client.ids[0]}", headers=headers).status_code == 401
        assert client.post(f"/api/v1/plans/{p['id']}/answer", json={"player_id": client.ids[1], "answer": "yes"}, headers=headers).status_code == 401
        assert client.post("/api/v1/players/find", json={"email": "ann@example.com"}, headers=headers).status_code == 401


def test_only_those_in_it_see_a_plan_and_the_start_is_in_utc(client):
    p = make(client)
    assert p["starts_at"] == "2099-07-01T18:00:00Z" and p["script"] == SCRIPT and p["storyteller"]["name"].startswith("Cy")
    assert make(client, planned_on="2099-01-01")["starts_at"] == "2099-01-01T19:00:00Z"  # winter time
    assert make(client, planned_at=None)["starts_at"] is None
    ann, bob, cy, dee = client.ids
    assert len(seen(client, ann)) == len(seen(client, bob)) == len(seen(client, cy)) == 3 and seen(client, dee) == []
    assert client.get(f"/api/v1/plans?player_id={ann}&since=2099-06-01").json()["plans"][0]["planned_on"] == "2099-07-01"


def test_answers_are_for_the_player_only_and_show_on_the_web_pages(client):
    p, (ann, bob, cy, dee) = make(client), client.ids
    url = f"/api/v1/plans/{p['id']}/answer"
    said = {x["id"]: x["answer"] for x in client.post(url, json={"player_id": bob, "answer": "maybe"}).json()["players"]}
    assert said == {ann: "", bob: "maybe"}
    assert client.post(url, json={"player_id": dee, "answer": "yes"}).status_code == 404
    assert client.post(url, json={"player_id": cy, "answer": "yes"}).status_code == 403  # the Storyteller sees it, but was not invited
    assert client.post(url, json={"player_id": bob, "answer": "perhaps"}).status_code == 422
    client.post(url, json={"player_id": bob, "answer": "yes"})
    assert [r["confirmed"] for r in db.plan_roster(p["id"])] == [False, True]
    db.set_confirmed(p["id"], bob, False)  # cancelled on the web page
    assert [r["answer"] for r in db.plan_roster(p["id"])] == ["", ""]


def test_the_owner_changes_a_plan_and_answers_stay(client):
    p, (ann, bob, cy, dee) = make(client), client.ids
    client.post(f"/api/v1/plans/{p['id']}/answer", json={"player_id": bob, "answer": "no"})
    assert client.put(f"/api/v1/plans/{p['id']}", json={"player_id": bob, "notes": "x"}).status_code == 403
    q = client.put(f"/api/v1/plans/{p['id']}", json={"player_id": ann, "planned_at": "21:30", "invited_ids": [bob, dee]}).json()
    assert q["planned_at"] == "21:30" and q["script"] == SCRIPT and {x["id"]: x["answer"] for x in q["players"]} == {bob: "no", dee: ""}
    for bad in ({"planned_on": "soon"}, {"planned_at": "25:00"}, {"time_zone": "Mars/Base"}, {"invited_ids": [999]}, {"script": {"roles": ["<b>"]}}, {"storyteller_id": "x"}, {"game": "chess"}):
        assert client.put(f"/api/v1/plans/{p['id']}", json={"player_id": ann, **bad}).status_code == 422, bad


def test_the_lobby_is_opened_by_the_host_or_the_storyteller(client):
    p, (ann, bob, cy, _) = make(client), client.ids
    url = f"/api/v1/plans/{p['id']}/lobby"
    assert client.post(url, json={"player_id": bob, "lobby": "ABCD"}).status_code == 403
    assert client.post(url, json={"player_id": cy, "lobby": "ABCD"}).json()["lobby"] == "ABCD"
    assert client.post(url, json={"player_id": ann, "lobby": "http://evil"}).status_code == 422


def test_addresses_are_for_the_host_only(client):
    p, (ann, bob, cy, dee) = make(client), client.ids
    url = f"/api/v1/plans/{p['id']}/emails?player_id="
    assert {x["id"]: x["email"] for x in client.get(f"{url}{ann}").json()["people"]} == {ann: "ann@example.com", bob: "bob@example.com", cy: "cy@example.com"}
    assert client.get(f"{url}{bob}").status_code == client.get(f"{url}{cy}").status_code == 403
    assert client.get(f"{url}{dee}").status_code == 404
    assert client.get(f"{url}{ann}", headers={"authorization": "Bearer read-secret"}).status_code == 401
    assert "@" not in client.get(f"/api/v1/plans?player_id={ann}").text and "@" not in client.get("/api/v1/players").text


def test_only_the_host_cancels(client):
    p, other, (ann, bob, cy, dee) = make(client), make(client), client.ids
    url = f"/api/v1/plans/{p['id']}"
    assert [client.delete(f"{url}?player_id={i}").status_code for i in (bob, cy, dee)] == [403, 403, 404]
    assert client.delete(f"{url}?player_id={ann}", headers={"authorization": "Bearer read-secret"}).status_code == 401
    assert len(seen(client, bob)) == 2
    assert client.delete(f"{url}?player_id={ann}").status_code == 200
    assert seen(client, ann) == seen(client, bob) == seen(client, cy) == [other["id"]]
    assert client.delete(f"{url}?player_id={ann}").status_code == 404


def test_find_by_email(client):
    assert client.post("/api/v1/players/find", json={"email": " BOB@example.com "}).json()["id"] == client.ids[1]
    assert client.post("/api/v1/players/find", json={"email": "zed@example.com"}).status_code == 404
    assert client.post("/api/v1/players/find", json={"email": ""}).status_code == 404


def test_an_older_database_gets_the_new_columns_and_keeps_its_answers(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    monkeypatch.setenv("DB_PATH", str(path))
    with sqlite3.connect(path) as c:
        c.executescript("""CREATE TABLE plans (id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL, game TEXT NOT NULL, planned_on TEXT NOT NULL DEFAULT '', planned_at TEXT,
              notes TEXT NOT NULL DEFAULT '', chores TEXT NOT NULL DEFAULT '[]', food TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL DEFAULT (datetime('now')));
            CREATE TABLE plan_players (id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id INTEGER NOT NULL, player_id INTEGER NOT NULL, invited INTEGER NOT NULL DEFAULT 1, confirmed INTEGER NOT NULL DEFAULT 0, UNIQUE(plan_id, player_id));
            INSERT INTO plans (owner_id, game, planned_on, planned_at) VALUES (1, 'botc', '2099-01-01', '20:00'); INSERT INTO plan_players (plan_id, player_id, confirmed) VALUES (1, 1, 1);""")
    db.init_db()
    db.init_db()  # and starting again changes nothing
    db.create_unlinked_player("Ann Old")
    assert db.get_plan(1)["script"] is None and db.plan_roster(1)[0]["answer"] == "yes"
