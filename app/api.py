"""Read-only JSON API (/api/v1). Bearer-token auth, separate from browser sessions and from the
import token. Exposes names and results only: never email, phone or notes."""
import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request

from . import db
from .games import all_games

PREFIX = "/api/v1"


def _require_token(request: Request) -> None:
    expected = os.environ.get("STATS_API_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="The stats API is not configured")
    if not secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {expected}"):
        raise HTTPException(status_code=401, detail="Invalid API token")


router = APIRouter(prefix=PREFIX, dependencies=[Depends(_require_token)])


def _rate(played: int, wins: int) -> float | None:
    return round(wins / played, 4) if played else None


def _player(p: dict) -> dict:
    return {
        "id": p["id"], "display_name": p["display"], "first_name": p["first_name"],
        "last_name": p["last_name"], "nickname": p["nickname"] or None, "has_login": p["has_login"],
    }


def _match(m: dict, detail: bool = False) -> dict:
    out = {
        "id": m["id"], "game": m["game"], "played_on": m["played_on"], "played_at": m["played_at"],
        "duration_seconds": m["duration_seconds"], "location_id": m["location_id"],
        "location": m["location"], "details": m["details"],
        "participants": [
            {k: p[k] for k in ("player_id", "player", "is_player", "won", "score", "rank")}
            for p in m["participants"]
        ],
    }
    if detail:
        out["participants"] = [
            {**mine, "details": full["details"]} for mine, full in zip(out["participants"], m["participants"])
        ]
        out["orbit"] = m.get("orbit")
    return out


def _records(matches: list[dict]) -> dict[int, dict[str, list[int]]]:
    """player_id -> game key -> [played, wins]."""
    out: dict[int, dict[str, list[int]]] = {}
    for m in matches:
        for p in m["participants"]:
            if p["player_id"] is None:
                continue
            counts = out.setdefault(p["player_id"], {}).setdefault(m["game"], [0, 0])
            counts[0] += 1
            counts[1] += int(p["won"])
    return out


@router.get("/games")
def games():
    return [{"key": g.key, "name": g.name} for g in all_games().values()]


@router.get("/players")
def players():
    records = _records(db.load_matches())
    result = []
    for p in db.list_players():
        per_game = records.get(p["id"], {})
        played = sum(c[0] for c in per_game.values())
        wins = sum(c[1] for c in per_game.values())
        result.append({**_player(p), "matches": played, "wins": wins, "win_rate": _rate(played, wins)})
    return result


@router.get("/players/{player_id}")
def player(player_id: int):
    p = db.get_player(player_id)
    if p is None:
        raise HTTPException(status_code=404, detail="Unknown player")
    per_game = _records(db.load_matches()).get(player_id, {})
    names = {k: g.name for k, g in all_games().items()}
    played = sum(c[0] for c in per_game.values())
    wins = sum(c[1] for c in per_game.values())
    return {
        **_player(p), "matches": played, "wins": wins, "win_rate": _rate(played, wins),
        "games": [
            {"game": k, "name": names.get(k, k), "matches": c[0], "wins": c[1], "win_rate": _rate(*c)}
            for k, c in sorted(per_game.items(), key=lambda kv: -kv[1][0])
        ],
    }


@router.get("/matches")
def matches(game: str | None = None, player_id: int | None = None, limit: int = 50, offset: int = 0):
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    found = db.load_matches(game)
    if player_id is not None:
        found = [m for m in found if any(p["player_id"] == player_id for p in m["participants"])]
    return {"total": len(found), "limit": limit, "offset": offset,
            "matches": [_match(m) for m in found[offset:offset + limit]]}


@router.get("/matches/{match_id}")
def match(match_id: int):
    found = db.load_matches(match_id=match_id)
    if not found:
        raise HTTPException(status_code=404, detail="Unknown match")
    return _match(found[0], detail=True)
