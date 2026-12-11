import pytest
from fastapi.testclient import TestClient

from app import db
from .conftest import sign_in
from app.db import display_name, norm
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    with TestClient(app) as c:
        yield c


def player_data(**over):
    data = {
        "first_name": "Ryan",
        "last_name": "de'Caneva",
        "nickname": "",
        "email": "ryan@example.com",
        "phone": "",
        "notes": "",
    }
    data.update(over)
    return data


def create(client, **over):
    return client.post("/players/new", data=player_data(**over), follow_redirects=False)


def test_norm_ignores_case_and_composed_vs_decomposed_accents():
    assert norm("José") == norm("JOSÉ") == norm("José")


def test_display_name_puts_nickname_in_brackets():
    assert display_name("Ryan", "de'Caneva", "Rye") == "Ryan de'Caneva (Rye)"
    assert display_name("Ryan", "de'Caneva", "") == "Ryan de'Caneva"


def test_same_name_is_allowed_when_emails_differ(client):
    assert create(client).status_code == 303
    assert create(client, email="other@example.com").status_code == 303
    assert create(client, email="third@example.com", nickname="Rye").status_code == 303


def test_nickname_is_optional_for_unique_names(client):
    assert create(client, nickname="").status_code == 303


def test_duplicate_email_is_rejected(client):
    create(client)
    r = create(client, first_name="Sam", last_name="Lee", email="RYAN@example.com")
    assert r.status_code == 422
    assert "already uses this email" in r.text


def test_contact_details_hidden_from_visitors_by_default(client):
    create(client)
    create(client, first_name="Sam", last_name="Lee", email="sam@example.com")
    login_as(client, 2, "sam@example.com")
    assert "ryan@example.com" not in client.get("/players/1").text


def test_contact_details_shown_when_player_opts_in(client):
    create(client, show_email="on")
    create(client, first_name="Sam", last_name="Lee", email="sam@example.com")
    login_as(client, 2, "sam@example.com")
    assert "ryan@example.com" in client.get("/players/1").text


def test_match_is_recorded_against_player_record(client):
    create(client)
    create(client, first_name="Sam", last_name="Lee", email="sam@example.com")
    login_as(client, 1, "ryan@example.com")
    r = client.post(
        "/games/mtg/new",
        data={
            "format": "Commander",
            "player_0_name": "Ryan de'Caneva",
            "player_1_name": "Sam Lee",
            "player_0_winner": "1",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303

    match = db.load_matches("mtg")[0]
    assert [p["player_id"] for p in match["participants"]] == [1, 2]
    assert [p["player"] for p in match["participants"]] == ["Ryan de'Caneva", "Sam Lee"]


def test_match_rejects_ambiguous_player_name(client):
    create(client)
    create(client, email="other@example.com")
    login_as(client, 1, "ryan@example.com")
    r = client.post(
        "/games/mtg/new",
        data={"format": "Commander", "player_0_name": "Ryan de'Caneva", "player_1_name": "Ryan de'Caneva"},
    )
    assert r.status_code == 422
    assert "More than one player" in r.text


def test_match_rejects_unknown_player(client):
    create(client)
    login_as(client, 1, "ryan@example.com")
    r = client.post(
        "/games/mtg/new",
        data={"format": "Commander", "player_0_name": "Nobody", "player_1_name": "Also Nobody"},
    )
    assert r.status_code == 422
    assert "No player called" in r.text


def test_player_page_shows_record_across_games(client):
    create(client)
    create(client, first_name="Sam", last_name="Lee", email="sam@example.com")
    login_as(client, 1, "ryan@example.com")
    client.post(
        "/games/mtg/new",
        data={"format": "Commander", "player_0_name": "Ryan de'Caneva", "player_1_name": "Sam Lee", "player_0_winner": "1"},
    )
    r = client.get("/players/1")
    assert r.status_code == 200
    assert "Matches played" in r.text
    assert "Magic: The Gathering" in r.text


def login_as(client, player_id, email=None, password=None):
    client.cookies.clear()
    sign_in(client, player_id)


def test_edit_form_requires_login(client):
    create(client)
    assert client.get("/players/1/edit", follow_redirects=False).status_code == 401


def test_player_can_edit_own_details(client):
    create(client)
    login_as(client, 1, "ryan@example.com")
    assert client.get("/players/1/edit").status_code == 200
    r = client.post("/players/1/edit", data=player_data(phone="0400 000 000"), follow_redirects=False)
    assert r.status_code == 303
    assert db.get_player(1)["phone"] == "0400 000 000"


def test_player_cannot_edit_someone_else(client):
    create(client)
    create(client, first_name="Sam", last_name="Lee", email="sam@example.com")
    login_as(client, 2, "sam@example.com")
    assert client.get("/players/1/edit").status_code == 403
    r = client.post("/players/1/edit", data=player_data(phone="999"))
    assert r.status_code == 403
    assert db.get_player(1)["phone"] == ""


def test_admin_can_edit_anyone_and_sees_private_details(client):
    create(client)
    create(client, first_name="Sam", last_name="Lee", email="sam@example.com")
    login_as(client, 1, "ryan@example.com")
    with db.connect() as conn:
        conn.execute("UPDATE players SET is_admin = 1 WHERE id = 1")

    assert "sam@example.com" in client.get("/players/2").text
    assert client.get("/players/2/edit").status_code == 200
    r = client.post("/players/2/edit", data=player_data(first_name="Sam", last_name="Lee", email="sam@example.com", phone="123"), follow_redirects=False)
    assert r.status_code == 303
    assert db.get_player(2)["phone"] == "123"


def make_admin_session(client):
    create(client)
    create(client, first_name="Sam", last_name="Lee", email="sam@example.com")
    login_as(client, 1, "ryan@example.com")
    with db.connect() as conn:
        conn.execute("UPDATE players SET is_admin = 1 WHERE id = 1")


def test_non_admin_cannot_delete_a_player(client):
    create(client)
    create(client, first_name="Sam", last_name="Lee", email="sam@example.com")
    login_as(client, 2, "sam@example.com")
    assert client.post("/players/1/delete").status_code == 403
    assert db.get_player(1) is not None


def test_admin_can_delete_a_player_and_their_matches_keep_the_name(client):
    make_admin_session(client)
    client.post(
        "/games/mtg/new",
        data={"format": "Commander", "player_0_name": "Ryan de'Caneva", "player_1_name": "Sam Lee", "player_0_winner": "1"},
    )
    r = client.post("/players/2/delete", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/players"
    assert db.get_player(2) is None
    assert "Sam Lee" not in client.get("/players").text

    match = db.load_matches("mtg")[0]
    sam = next(p for p in match["participants"] if p["player"] == "Sam Lee")
    assert sam["player_id"] is None


def test_deleting_your_own_account_logs_you_out(client):
    make_admin_session(client)
    db.set_admin(2, True)  # a second admin, so player 1 isn't the last one
    client.post("/players/1/delete")
    assert client.get("/players/1/edit", follow_redirects=False).status_code == 401


def test_cannot_delete_the_last_admin(client):
    make_admin_session(client)
    r = client.post("/players/1/delete")
    assert r.status_code == 422
    assert db.get_player(1) is not None






# ---- decanID sign-in -------------------------------------------------------

ISS = "https://sso.example/application/o/game-stats/"


def test_first_sso_sign_in_links_the_player_with_the_same_email(client):
    create(client)
    pid = db.sso_player(ISS, "sub-1", "ryan@example.com", ("Ryan", "de'Caneva"), False)
    assert pid == 1
    assert db.get_player(1)["has_login"] is True
    # Later sign-ins find the player by subject, even if the email has since changed.
    assert db.sso_player(ISS, "sub-1", "new@example.com", ("X", "Y"), False) == 1


def test_sso_creates_a_player_for_a_new_verified_email(client):
    pid = db.sso_player(ISS, "sub-2", "fresh@example.com", ("Fresh", "Face"), False)
    assert db.get_player(pid)["display"] == "Fresh Face"


def test_sso_refuses_an_email_already_tied_to_another_identity(client):
    create(client)
    db.sso_player(ISS, "sub-1", "ryan@example.com", ("Ryan", "de'Caneva"), False)
    assert db.sso_player(ISS, "sub-other", "ryan@example.com", ("Ryan", "Imposter"), False) is None


def test_sso_without_a_verified_email_cannot_link_or_create(client):
    create(client)
    assert db.sso_player(ISS, "sub-3", "", ("Ryan", "de'Caneva"), False) is None


def test_admin_rights_follow_the_group_on_each_sign_in(client):
    create(client)
    db.sso_player(ISS, "sub-1", "ryan@example.com", ("Ryan", "de'Caneva"), True)
    assert db.get_player(1)["is_admin"] is True
    db.sso_player(ISS, "sub-1", "ryan@example.com", ("Ryan", "de'Caneva"), False)
    assert db.get_player(1)["is_admin"] is False


def test_unauthenticated_requests_get_the_sign_in_page(client):
    r = client.get("/games")
    assert r.status_code == 401
    assert "/auth/login" in r.text


def test_password_login_routes_are_gone(client):
    create(client)
    assert client.post("/login", data={"email": "ryan@example.com", "password": "x"}).status_code in (401, 405)
    assert client.post("/players/1/login-link").status_code == 401
    assert client.get("/confirm/abc").status_code == 401


def test_sign_in_redirects_to_decanid_with_pkce(client, monkeypatch):
    from app import oidc
    monkeypatch.setattr(oidc, "discovery", lambda: {"authorization_endpoint": "https://sso.example/authorize"})
    r = client.get("/auth/login", follow_redirects=False)
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc.startswith("https://sso.example/authorize?")
    for part in ("client_id=game-stats", "code_challenge_method=S256", "code_challenge=", "state=", "nonce="):
        assert part in loc


def test_callback_rejects_a_bad_state(client, monkeypatch):
    from app import oidc
    monkeypatch.setattr(oidc, "discovery", lambda: {"authorization_endpoint": "https://sso.example/authorize"})
    client.get("/auth/login", follow_redirects=False)
    r = client.get("/auth/callback?code=abc&state=wrong", follow_redirects=False)
    assert r.status_code == 401
    assert client.get("/games", follow_redirects=False).status_code == 401


def test_unlinked_player_gets_decanid_badge_only_after_linking(client):
    pid = db.create_unlinked_player("Gabe Lin")
    assert db.get_player(pid)["display"] == "Gabe Lin"
    login_as(client, pid)
    assert "tag-decanid" not in client.get("/players").text
    db.sso_player(ISS, "sub-gabe", "gabe@example.com", ("Gabe", "Lin"), False)
    # No player has that email, so a new record is made; link the placeholder one by email instead.
    with db.connect() as conn:
        conn.execute("UPDATE players SET email = 'g2@example.com', email_key = 'g2@example.com' WHERE id = ?", (pid,))
    assert db.sso_player(ISS, "sub-g2", "g2@example.com", ("Gabe", "Lin"), False) == pid
    assert "tag-decanid" in client.get("/players").text


def test_plan_roster_adds_unknown_players_instead_of_failing(client):
    create(client)
    login_as(client, 1)
    ids, errors = __import__("app.main", fromlist=["x"])._resolve_invited_names(["Jamie", "Ryan de'Caneva"])
    assert errors == []
    assert db.get_player(ids[0])["display"] == "Jamie"
    assert ids[1] == 1


def test_force_link_ties_a_player_to_a_different_decanid_email(client):
    create(client)
    assert db.set_forced_link(1, "Other@Example.com") is None
    assert db.get_player(1)["link_email"] == "other@example.com"
    assert db.sso_player(ISS, "sub-f", "other@example.com", ("Someone", "Else"), False) == 1
    player = db.get_player(1)
    assert player["has_login"] and player["link_email"] is None


def test_force_link_rejects_linked_players_and_duplicate_pending_emails(client):
    create(client)
    create(client, email="two@example.com")
    assert db.set_forced_link(1, "x@example.com") is None
    assert db.set_forced_link(2, "x@example.com") is not None
    assert db.set_forced_link(1, "") is None and db.get_player(1)["link_email"] is None
    db.sso_player(ISS, "sub-1", "ryan@example.com", ("Ryan", "de'Caneva"), False)
    assert db.set_forced_link(1, "y@example.com") is not None


def test_player_page_details_show_role_and_decanid(client):
    create(client)
    db.sso_player(ISS, "sub-1", "ryan@example.com", ("Ryan", "de'Caneva"), True)
    sign_in(client, 1)
    html = client.get("/players/1").text
    assert "<dt>Role</dt>" in html and "<dd>Admin</dd>" in html and "<dd>Linked</dd>" in html
