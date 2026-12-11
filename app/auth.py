import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from . import db

# Renamed when decanID replaced passwords, so old password-login cookies stop working.
COOKIE = "game_stats_sso_session"
FLOW_COOKIE = "game_stats_sso_flow"


def _secret() -> bytes:
    """Signing key: SECRET_KEY if set, otherwise a random key kept next to the database."""
    env = os.environ.get("SECRET_KEY")
    if env:
        return env.encode()
    path = Path(db.db_path()).parent / "secret.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32))
    return path.read_text().strip().encode()


def _sign(player_id: int) -> str:
    return hmac.new(_secret(), str(player_id).encode(), hashlib.sha256).hexdigest()


def session_value(player_id: int) -> str:
    return f"{player_id}.{_sign(player_id)}"


def read_session(value: str | None) -> int | None:
    if not value or "." not in value:
        return None
    raw, sig = value.split(".", 1)
    if not raw.isdigit() or not hmac.compare_digest(sig, _sign(int(raw))):
        return None
    return int(raw)


def sign_blob(data: dict, ttl: int) -> str:
    """A short-lived signed JSON value, used for the in-flight sign-in (state, nonce, verifier)."""
    body = base64.urlsafe_b64encode(json.dumps({**data, "exp": int(time.time()) + ttl}).encode()).decode()
    return f"{body}.{hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest()}"


def read_blob(value: str | None) -> dict | None:
    if not value or "." not in value:
        return None
    body, sig = value.rsplit(".", 1)
    if not hmac.compare_digest(sig, hmac.new(_secret(), body.encode(), hashlib.sha256).hexdigest()):
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(body.encode()))
    except ValueError:
        return None
    return data if data.get("exp", 0) >= time.time() else None
