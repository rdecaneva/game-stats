"""Turn a finished Orbit game (sent by Orbit's server) into a Twilight Imperium 4 match."""
import re
from datetime import date

from . import db
from .stats import format_duration

MAX_PLAYERS = 8


class BadPayload(ValueError):
    pass


def _text(value, limit: int = 120) -> str:
    return " ".join(str(value or "").split())[:limit]


def _check(payload: dict) -> tuple[str, str, list[dict]]:
    if not isinstance(payload, dict):
        raise BadPayload("Expected a JSON object.")
    game_id = _text(payload.get("orbitGameId"), 80)
    if not game_id:
        raise BadPayload("orbitGameId is required.")
    played_on = _text(payload.get("playedOn"), 10)
    try:
        date.fromisoformat(played_on)
    except ValueError:
        raise BadPayload("playedOn must be an ISO date.") from None
    players = payload.get("players")
    if not isinstance(players, list) or not 2 <= len(players) <= MAX_PLAYERS:
        raise BadPayload(f"Between 2 and {MAX_PLAYERS} players are required.")
    for p in players:
        if not isinstance(p, dict) or not _text(p.get("name")):
            raise BadPayload("Every player needs a name.")
        if not isinstance(p.get("score"), int) or isinstance(p.get("score"), bool):
            raise BadPayload("Every player needs an integer score.")
    return game_id, played_on, players


def _stats(stats, cards) -> dict:
    """One player's Orbit stats, plus the labels the match page shows."""
    stats = dict(stats) if isinstance(stats, dict) else {}
    names = [_text(c, 40) for c in cards] if isinstance(cards, list) else []
    counts = stats.get("pickCounts") if isinstance(stats.get("pickCounts"), dict) else {}
    stats["pickNames"] = {
        (names[int(k) - 1] if str(k).isdigit() and 0 < int(k) <= len(names) else f"Card {k}"): n
        for k, n in sorted(counts.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 99)
    }
    ms = stats.get("averageTurnMs")
    if isinstance(ms, (int, float)) and ms > 0:
        stats["averageTurnLabel"] = format_duration(ms / 1000)
    return stats


def import_game(payload: dict) -> dict:
    """Create (or refresh the Orbit data of) the match for an Orbit game. Idempotent per game id."""
    game_id, played_on, players = _check(payload)
    existing = db.orbit_match_id(game_id)
    data = {k: payload.get(k) for k in ("name", "rounds", "target", "cards", "game", "winnerNames")}
    data["players"] = {_text(p["name"]): _stats(p.get("stats"), data.get("cards")) for p in players}
    if existing is not None:
        db.save_orbit_data(existing, game_id, data)
        return {"match_id": existing, "created": False, "linked": [], "created_players": [], "ambiguous": []}

    linked, created_players, ambiguous, participants = [], [], [], []
    for p in players:
        name = _text(p["name"])
        ids = db.find_player_ids_by_label(name)
        if len(ids) == 1:
            player_id = ids[0]
            linked.append(name)
        elif not ids:
            player_id = db.create_unlinked_player(name)
            created_players.append(name)
        else:
            player_id = None
            ambiguous.append(name)
        faction = _text(p.get("faction"))
        participants.append({
            "player_id": player_id, "label": name, "is_player": True, "won": bool(p.get("won")),
            "score": p["score"], "details": {"faction": faction} if faction else {},
        })
    seconds = payload.get("durationSeconds")
    duration = int(seconds) if isinstance(seconds, (int, float)) and seconds > 0 else None
    note = f"Imported from Orbit ({_text(payload.get('name'), 60)})" if payload.get("name") else "Imported from Orbit"
    if not any(p["won"] for p in participants):
        note += ". No player reached the victory point target."
    match_id = db.insert_match("ti4", played_on, {"notes": note}, participants, duration_seconds=duration)
    db.save_orbit_data(match_id, game_id, data)
    return {"match_id": match_id, "created": True, "linked": linked,
            "created_players": created_players, "ambiguous": ambiguous}
