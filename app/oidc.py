"""decanID sign-in: OpenID Connect authorization code flow with PKCE (S256).

Configuration comes from the environment so the same image can point at another issuer:
OIDC_ISSUER, OIDC_CLIENT_ID, PUBLIC_ORIGIN (used to build the callback, never request.url).
"""
import base64
import hashlib
import json
import os
import secrets
import urllib.parse
import urllib.request

import jwt

ISSUER = os.environ.get("OIDC_ISSUER", "https://sso.decaneva.cloud/application/o/game-stats/")
CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "game-stats")
ORIGIN = os.environ.get("PUBLIC_ORIGIN", "https://stats.decaneva.cloud").rstrip("/")
ADMIN_GROUP = os.environ.get("OIDC_ADMIN_GROUP", "stats-admins")
USER_GROUP = os.environ.get("OIDC_USER_GROUP", "stats-users")
REDIRECT_URI = ORIGIN + "/auth/callback"
SCOPES = "openid profile email"

_discovery: dict | None = None
_jwks: jwt.PyJWKClient | None = None


class SignInError(Exception):
    """A sign-in that failed in a way worth telling the person about."""


def _fetch(url: str, data: dict | None = None) -> dict:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    request = urllib.request.Request(url, data=body, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def discovery() -> dict:
    global _discovery
    if _discovery is None:
        found = _fetch(ISSUER + ".well-known/openid-configuration")
        if found.get("issuer") != ISSUER:
            raise SignInError("decanID returned an unexpected issuer.")
        _discovery = found
    return _discovery


def begin() -> tuple[str, dict]:
    """The decanID authorize URL, plus the values to keep until the callback."""
    flow = {
        "state": secrets.token_urlsafe(24),
        "nonce": secrets.token_urlsafe(24),
        "verifier": secrets.token_urlsafe(48),
    }
    challenge = base64.urlsafe_b64encode(hashlib.sha256(flow["verifier"].encode()).digest()).rstrip(b"=").decode()
    query = urllib.parse.urlencode({
        "response_type": "code", "client_id": CLIENT_ID, "redirect_uri": REDIRECT_URI,
        "scope": SCOPES, "state": flow["state"], "nonce": flow["nonce"],
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    return f"{discovery()['authorization_endpoint']}?{query}", flow


def complete(code: str, flow: dict) -> dict:
    """Trade the code for tokens and return the verified ID-token claims."""
    global _jwks
    meta = discovery()
    tokens = _fetch(meta["token_endpoint"], {
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
        "client_id": CLIENT_ID, "code_verifier": flow["verifier"],
    })
    if _jwks is None:
        _jwks = jwt.PyJWKClient(meta["jwks_uri"])
    id_token = tokens["id_token"]
    key = _jwks.get_signing_key_from_jwt(id_token).key
    claims = jwt.decode(
        id_token, key, algorithms=["RS256"], audience=CLIENT_ID, issuer=ISSUER,
        options={"require": ["exp", "iat", "sub", "iss", "aud"]},
    )
    if not secrets.compare_digest(str(claims.get("nonce", "")), flow["nonce"]):
        raise SignInError("The sign-in response did not match this browser. Please try again.")
    return claims


def names(claims: dict) -> tuple[str, str]:
    """First and last name for a new player, from the best claims decanID gave us."""
    first, last = claims.get("given_name"), claims.get("family_name")
    if not (first and last):
        parts = (claims.get("name") or claims.get("preferred_username") or claims["email"].split("@")[0]).split()
        first, last = parts[0], " ".join(parts[1:]) or "-"
    return first, last


def logout_url() -> str:
    try:
        end = discovery().get("end_session_endpoint")
    except Exception:
        end = None
    if not end:
        return "/"
    return end + "?" + urllib.parse.urlencode({"post_logout_redirect_uri": ORIGIN + "/"})
