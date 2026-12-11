import pytest
from fastapi.testclient import TestClient

from app import db
from .conftest import sign_in
from app.main import app

PASSWORD = "test-password"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    with TestClient(app) as c:
        yield c


def signup(client, first, last, email):
    """Create a player with a password set, logged in as them. Returns their player id."""
    r = client.post(
        "/players/new",
        data={"first_name": first, "last_name": last, "email": email},
        follow_redirects=False,
    )
    player_id = int(r.headers["location"].rsplit("/", 1)[1])
    sign_in(client, player_id)
    return player_id


def login_as(client, email):
    client.cookies.clear()
    with db.connect() as conn:
        player_id = conn.execute("SELECT id FROM players WHERE email_key = ?", (email.casefold(),)).fetchone()["id"]
    sign_in(client, player_id)


def make_admin(player_id: int) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE players SET is_admin = 1 WHERE id = ?", (player_id,))


def create_plan(client, invited_ids, access_ids=(), game="mtg", planned_on="2099-01-01"):
    """Creates the plan as whoever the client is currently logged in as. invited_ids
    are resolved to display names first, since the roster field is now a name textbox."""
    names = [db.get_player(i)["display"] for i in invited_ids]
    r = client.post(
        "/planning/new",
        data={
            "game": game,
            "planned_on": planned_on,
            "invited_name": names,
            "access": [str(i) for i in access_ids],
        },
        follow_redirects=False,
    )
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def test_uninvited_player_gets_404_on_view_and_not_in_their_list(client):
    owner_email = "owner@example.com"
    owner_id = signup(client, "Owner", "One", owner_email)
    login_as(client, owner_email)
    plan_id = create_plan(client, [owner_id])

    outsider_id = signup(client, "Out", "Sider", "outsider@example.com")
    assert client.get(f"/planning/{plan_id}").status_code == 404
    assert client.post(
        f"/planning/{plan_id}/players/{outsider_id}/confirm",
        data={"confirmed": "1"},
        follow_redirects=False,
    ).status_code == 404
    assert "No plans yet" in client.get("/planning").text


def test_invited_player_can_confirm_only_themselves(client):
    owner_email = "owner@example.com"
    owner_id = signup(client, "Owner", "One", owner_email)
    guest_id = signup(client, "Guest", "Two", "guest@example.com")

    login_as(client, owner_email)
    plan_id = create_plan(client, [owner_id, guest_id])

    login_as(client, "guest@example.com")
    r = client.post(
        f"/planning/{plan_id}/players/{guest_id}/confirm",
        data={"confirmed": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    roster = {row["player_id"]: row for row in db.plan_roster(plan_id)}
    assert roster[guest_id]["confirmed"] is True

    # But not on behalf of the owner.
    r = client.post(
        f"/planning/{plan_id}/players/{owner_id}/confirm",
        data={"confirmed": "1"},
        follow_redirects=False,
    )
    assert r.status_code == 403


def test_clone_resets_confirmations_and_date(client):
    owner_email = "owner@example.com"
    owner_id = signup(client, "Owner", "One", owner_email)
    guest_id = signup(client, "Guest", "Two", "guest@example.com")

    login_as(client, owner_email)
    plan_id = create_plan(client, [owner_id, guest_id])

    login_as(client, "guest@example.com")
    client.post(f"/planning/{plan_id}/players/{guest_id}/confirm", data={"confirmed": "1"})

    login_as(client, owner_email)
    r = client.post(f"/planning/{plan_id}/clone", follow_redirects=False)
    assert r.status_code == 303
    new_id = int(r.headers["location"].split("/")[2])

    new_roster = {row["player_id"]: row for row in db.plan_roster(new_id)}
    assert set(new_roster) == {owner_id, guest_id}
    assert all(not row["confirmed"] for row in new_roster.values())
    assert db.get_plan(new_id)["planned_on"] == ""


def test_only_owner_or_admin_can_clone(client):
    owner_email = "owner@example.com"
    owner_id = signup(client, "Owner", "One", owner_email)
    guest_id = signup(client, "Guest", "Two", "guest@example.com")

    login_as(client, owner_email)
    plan_id = create_plan(client, [owner_id, guest_id])

    login_as(client, "guest@example.com")
    assert client.post(f"/planning/{plan_id}/clone", follow_redirects=False).status_code == 404
    assert client.get(f"/planning/{plan_id}/edit").status_code == 404


def test_permissions_grant_access_without_being_invited(client):
    owner_email = "owner@example.com"
    owner_id = signup(client, "Owner", "One", owner_email)
    helper_id = signup(client, "Helper", "Two", "helper@example.com")

    login_as(client, owner_email)
    plan_id = create_plan(client, invited_ids=[owner_id], access_ids=[helper_id])

    login_as(client, "helper@example.com")
    assert client.get(f"/planning/{plan_id}").status_code == 200
    # Granted access to view, but not the owner, so no edit rights.
    assert client.get(f"/planning/{plan_id}/edit").status_code == 404


def test_without_permissions_or_invite_still_404s(client):
    owner_email = "owner@example.com"
    owner_id = signup(client, "Owner", "One", owner_email)
    signup(client, "Out", "Sider", "outsider@example.com")

    login_as(client, owner_email)
    plan_id = create_plan(client, invited_ids=[owner_id])

    login_as(client, "outsider@example.com")
    assert client.get(f"/planning/{plan_id}").status_code == 404


def test_unknown_player_name_is_added_as_a_new_player(client):
    owner_email = "owner@example.com"
    signup(client, "Owner", "One", owner_email)
    login_as(client, owner_email)

    r = client.post(
        "/planning/new",
        data={"game": "mtg", "planned_on": "2099-01-01", "invited_name": "Nobody Here"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    assert any(p["display"] == "Nobody Here" and not p["has_login"] for p in db.list_players())


def test_ambiguous_player_name_is_rejected(client):
    owner_email = "owner@example.com"
    signup(client, "Owner", "One", owner_email)
    signup(client, "Owner", "One", "owner2@example.com")  # same display name, different email
    login_as(client, owner_email)

    r = client.post(
        "/planning/new",
        data={"game": "mtg", "planned_on": "2099-01-01", "invited_name": "Owner One"},
        follow_redirects=False,
    )
    assert r.status_code == 422
    assert "More than one player" in r.text


def test_export_pdf_is_gated_like_the_plan_and_downloadable(client):
    owner_email = "owner@example.com"
    owner_id = signup(client, "Owner", "One", owner_email)
    login_as(client, owner_email)
    plan_id = create_plan(client, [owner_id])

    r = client.get(f"/planning/{plan_id}/export.pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")

    signup(client, "Out", "Sider", "outsider@example.com")
    assert client.get(f"/planning/{plan_id}/export.pdf").status_code == 404


def test_deleting_invited_player_does_not_break_plan(client):
    owner_email = "owner@example.com"
    owner_id = signup(client, "Owner", "One", owner_email)
    make_admin(owner_id)
    guest_id = signup(client, "Guest", "Two", "guest@example.com")

    login_as(client, owner_email)
    plan_id = create_plan(client, [owner_id, guest_id])

    r = client.post(f"/players/{guest_id}/delete", follow_redirects=False)
    assert r.status_code == 303
    roster = db.plan_roster(plan_id)
    assert all(row["player_id"] != guest_id for row in roster)
    assert db.get_plan(plan_id) is not None
