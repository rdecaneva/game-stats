"""Read-only JSON API (/api/v1). Bearer-token auth, separate from browser sessions and from the
import token. Exposes names and results only: never email, phone or notes.
The one exception is in plan_api.py: the addresses for the invitations to a plan, for its host."""
import os
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request

from . import db
from .botc_stats import player_stats
from .games import all_games

PREFIX = "/api/v1"


def _require_token(request: Request) -> None:
    """Accept a token made on the admin page, or the STATS_API_TOKEN environment value."""
    header = request.headers.get("authorization", "")
    given = header[7:] if header.startswith("Bearer ") else ""
    env = os.environ.get("STATS_API_TOKEN", "")
    if env and secrets.compare_digest(given, env):
        return
    if db.check_api_token(given):
        return
    if not env and not db.list_api_tokens():
        raise HTTPException(status_code=503, detail="The stats API is not configured")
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


def _favourite_factions(matches: list[dict]) -> dict[int, dict]:
    """player_id -> their most-played faction ({name, times}); ties go to the alphabetically first."""
    counts: dict[int, dict[str, int]] = {}
    for m in matches:
        for p in m["participants"]:
            faction = (p["details"] or {}).get("faction")
            if p["player_id"] is not None and faction:
                counts.setdefault(p["player_id"], {}).setdefault(faction, 0)
                counts[p["player_id"]][faction] += 1
    return {
        pid: {"name": name, "times": n}
        for pid, c in counts.items()
        for name, n in [min(c.items(), key=lambda kv: (-kv[1], kv[0]))]
    }


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


def _top(counter: dict[str, int]) -> dict | None:
    if not counter:
        return None
    name, times = min(counter.items(), key=lambda kv: (-kv[1], kv[0]))
    return {"name": name, "times": times}


def _profiles(matches: list[dict]) -> dict[int, dict]:
    """player_id -> things worth a fun fact: when, where and how long they play, and how they do."""
    mine: dict[int, list[tuple[dict, dict]]] = {}
    for m in matches:
        for p in m["participants"]:
            if p["player_id"] is not None:
                mine.setdefault(p["player_id"], []).append((m, p))
    out = {}
    for pid, rows in mine.items():
        rows.sort(key=lambda r: (r[0]["played_on"] or "", r[0]["played_at"] or "", r[0]["id"]))
        months: dict[str, int] = {}
        places: dict[str, int] = {}
        factions: dict[str, list[int]] = {}
        durations = []
        for m, p in rows:
            date = m["played_on"] or ""
            if len(date) >= 7 and date[5:7].isdigit() and 1 <= int(date[5:7]) <= 12:
                name = MONTHS[int(date[5:7]) - 1]
                months[name] = months.get(name, 0) + 1
            if m["location"]:
                places[m["location"]] = places.get(m["location"], 0) + 1
            faction = (p["details"] or {}).get("faction")
            if faction:
                f = factions.setdefault(faction, [0, 0])
                f[0] += 1
                f[1] += int(p["won"])
            if m["duration_seconds"]:
                durations.append(m["duration_seconds"])
        # Current run of the same result, newest match backwards.
        streak = 0
        for _, p in reversed(rows):
            if streak and bool(p["won"]) != (streak > 0):
                break
            streak += 1 if p["won"] else -1
        qualified = [(n, g, w) for n, (g, w) in factions.items() if g >= 2]
        best = max(qualified, key=lambda t: (t[2] / t[1], t[1], t[0]), default=None)
        out[pid] = {
            "first_played_on": rows[0][0]["played_on"], "last_played_on": rows[-1][0]["played_on"],
            "peak_month": _top(months), "favourite_location": _top(places),
            "average_duration_seconds": round(sum(durations) / len(durations)) if durations else None,
            "longest_game_seconds": max(durations) if durations else None,
            "best_faction": {"name": best[0], "games": best[1], "wins": best[2]} if best else None,
            "streak": streak,  # +N: N wins in a row, -N: N losses in a row
        }
    return out


@router.get("/games")
def games():
    return [{"key": g.key, "name": g.name} for g in all_games().values()]


@router.get("/players")
def players(game: str | None = None):
    """All players with their record; `game` limits the record to one game key (for example ti4)."""
    found = db.load_matches(game)
    records = _records(found)
    factions = _favourite_factions(found)
    profiles = _profiles(found)
    result = []
    for p in db.list_players():
        per_game = records.get(p["id"], {})
        played = sum(c[0] for c in per_game.values())
        wins = sum(c[1] for c in per_game.values())
        result.append({**_player(p), "matches": played, "wins": wins, "win_rate": _rate(played, wins),
                       "favourite_faction": factions.get(p["id"]),
                       "profile": profiles.get(p["id"])})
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


@router.get("/players/{player_id}/botc")
def player_botc(player_id: int):
    """One player's Blood on the Clocktower totals over all their games: by side, character and script."""
    if db.get_player(player_id) is None:
        raise HTTPException(status_code=404, detail="Unknown player")
    return player_stats(db.load_matches("botc"), player_id)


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
