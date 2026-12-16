"""Turn a finished Blood on the Clocktower game (sent by the botc server) into a stats match."""
from datetime import date

from . import db
from .games.botc import SCRIPTS
from .ranking import assign_ranks
from .tabletop_import import BadPayload, _resolve, _text

LOCATION = "Ravenswood Table"
MAX_PLAYERS = 15
ID_PREFIX = "botc:"  # shares the tabletop_matches table, which keeps imports idempotent per game id


def _check(payload: dict) -> tuple[str, str, list[dict]]:
    if not isinstance(payload, dict):
        raise BadPayload("Expected a JSON object.")
    game_id = _text(payload.get("gameId"), 80)
    if not game_id:
        raise BadPayload("gameId is required.")
    played_on = _text(payload.get("playedOn"), 10)
    try:
        date.fromisoformat(played_on)
    except ValueError:
        raise BadPayload("playedOn must be an ISO date.") from None
    if _text(payload.get("winner")).lower() not in ("good", "evil"):
        raise BadPayload("winner must be good or evil.")
    players = payload.get("players")
    if not isinstance(players, list) or not 5 <= len(players) <= MAX_PLAYERS:
        raise BadPayload(f"Between 5 and {MAX_PLAYERS} players are required.")
    for p in players:
        if not isinstance(p, dict) or not _text(p.get("name")):
            raise BadPayload("Every player needs a name.")
        if _text(p.get("alignment")).lower() not in ("good", "evil"):
            raise BadPayload("Every player needs an alignment of good or evil.")
    return ID_PREFIX + game_id, played_on, players


def _script(value: str) -> str:
    wanted = db.norm(value)
    return next((s for s in SCRIPTS if db.norm(s) == wanted), "Other") if wanted else "Other"


def import_game(payload: dict, dry_run: bool = False) -> dict:
    """Create (or correct) the match for a finished game. Idempotent per game id."""
    key, played_on, players = _check(payload)
    winner = _text(payload.get("winner")).lower()
    existing = db.tabletop_match_id(key)
    linked, created, ambiguous, participants = [], [], [], []
    for p in players:
        player_id, label, how = _resolve(p, create=not dry_run)
        {"linked": linked, "created": created, "ambiguous": ambiguous}[how].append(label)
        side = _text(p.get("alignment")).lower()
        participants.append({"player_id": player_id, "label": label, "is_player": True, "won": side == winner, "score": None,
                             "details": {k: v for k, v in {"character": _text(p.get("character"), 60), "alignment": side.title()}.items() if v}})
    st = payload.get("storyteller")
    if isinstance(st, dict) and _text(st.get("name")):
        player_id, label, how = _resolve(st, create=not dry_run)
        {"linked": linked, "created": created, "ambiguous": ambiguous}[how].append(label)
        participants.append({"player_id": player_id, "label": label, "is_player": False, "won": False, "score": None,
                             "details": {"character": "Storyteller"}})
    assign_ranks(participants)
    result = {"created": existing is None, "linked": linked, "created_players": created, "ambiguous": ambiguous}
    if dry_run:
        return {**result, "match_id": existing, "dry_run": True}
    seconds = payload.get("durationSeconds")
    duration = int(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0 else None
    base = {"script": _script(_text(payload.get("script"), 40)), "winner": winner.title()}
    if _text(payload.get("scriptName"), 60):  # the script's own name (a saved or imported script), not just its category
        base["script_name"] = _text(payload.get("scriptName"), 60)
    if _text(payload.get("scriptAuthor"), 60):
        base["script_author"] = _text(payload.get("scriptAuthor"), 60)
    if existing is not None:  # a correction: keep what was edited on the stats side
        row = db.match_row(existing)
        db.update_match(existing, row["played_on"], {**row["details"], **base}, participants, played_at=row["played_at"],
                        location_id=row["location_id"] or db.location_id_for(LOCATION),
                        duration_seconds=row["duration_seconds"] or duration)
        return {**result, "match_id": existing, "created": False}
    match_id = db.insert_match("botc", played_on, {**base, "notes": "Imported from Ravenswood Table"}, participants,
                               location_id=db.location_id_for(LOCATION), duration_seconds=duration)
    db.link_tabletop_match(match_id, key)
    return {**result, "match_id": match_id}
