import pytest

from app import auth, main


@pytest.fixture(autouse=True)
def open_player_creation(monkeypatch):
    """Production has no public sign-up (players arrive through decanID), but test setup
    creates players through the form without first signing in."""
    monkeypatch.setattr(main, "PUBLIC_PREFIXES", main.PUBLIC_PREFIXES + ("/players/new",))


def sign_in(client, player_id: int) -> None:
    """Start a session as an existing player, as the decanID callback would."""
    client.cookies.set(auth.COOKIE, auth.session_value(player_id))
