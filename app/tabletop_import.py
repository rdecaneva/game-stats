"""Turn a finished MTG Tabletop game (sent by the tabletop's server) into a Magic: The Gathering match."""
from datetime import date

from . import db
from .games.mtg import FORMATS
from .ranking import assign_ranks

LOCATION = "MTG Application"
MAX_PLAYERS = 12  # (the stats form allows 6, but a Two-Headed Giant or a big pod is still a real game)


class BadPayload(ValueError):
    pass


def _text(value, limit: int = 120) -> str:
    return " ".join(str(value or "").split())[:limit]


def _format(value: str) -> str:
    wanted = db.norm(value)
    return next((f for f in FORMATS if db.norm(f) == wanted), "Other") if wanted else "Commander"


def _check(payload: dict) -> tuple[str, str, list[dict]]:
    if not isinstance(payload, dict):
        raise BadPayload("Expected a JSON object.")
    game_id = _text(payload.get("tabletopId"), 80)
    if not game_id:
        raise BadPayload("tabletopId is required.")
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
        if p.get("result") not in ("won", "lost", "ended"):
            raise BadPayload("Every player needs a result of won, lost or ended.")
    return game_id, played_on, players


def _resolve(p: dict, create: bool) -> tuple[int | None, str, str]:
    """(player id, label, how). Matches by verified email first, then by an unambiguous full name; otherwise
    the person is added. `how` is linked, created, or ambiguous. With create=False nothing is written."""
    first, last = _text(p.get("firstName"), 60), _text(p.get("lastName"), 60)
    nickname = _text(p.get("name"), 60)
    if not first:
        first, _, rest = nickname.partition(" ")
        last = last or rest
    label = " ".join(f"{first} {last}".split()) or nickname
    email = _text(p.get("email"), 200)
    ids = db.player_ids_by_email(email) if email else []
    if len(ids) == 1:
        return ids[0], label, "linked"
    ids = db.find_player_ids_by_label(label)
    if len(ids) == 1:
        return ids[0], label, "linked"
    if len(ids) > 1:
        return None, label, "ambiguous"
    if not create:
        return None, label, "created"
    if email:
        return db.create_player_with_email(first, last, email), label, "created"
    return db.create_unlinked_player(label), label, "created"


def import_game(payload: dict, dry_run: bool = False) -> dict:
    """Create (or correct) the match for a tabletop game. Idempotent per tabletop game id.
    With dry_run nothing is written; the answer says what would happen, including how many Magic matches
    the stats app already has on that date (a night someone typed in by hand would be counted twice)."""
    game_id, played_on, players = _check(payload)
    existing = db.tabletop_match_id(game_id)
    linked, created, ambiguous, participants = [], [], [], []
    for p in players:
        player_id, label, how = _resolve(p, create=not dry_run)
        {"linked": linked, "created": created, "ambiguous": ambiguous}[how].append(label)
        deck = _text(p.get("deck"), 120)
        participants.append({"player_id": player_id, "label": label, "is_player": True, "won": p["result"] == "won",
                             "score": None, "details": {"deck": deck} if deck and deck != "Unnamed deck" else {}})
    assign_ranks(participants)
    result = {"created": existing is None, "linked": linked, "created_players": created, "ambiguous": ambiguous,
              "same_night_matches": db.count_matches_on("mtg", played_on) - (1 if existing else 0)}
    if dry_run:
        return {**result, "match_id": existing, "dry_run": True}
    seconds = payload.get("durationSeconds")
    duration = int(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0 else None
    turns = payload.get("turns")
    base = {"format": _format(_text(payload.get("format"), 30))}
    if isinstance(turns, int) and not isinstance(turns, bool) and turns > 0:
        base["turns"] = turns
    if existing is not None:  # a correction (a changed winner, say): keep what was edited on the stats side
        row = db.match_row(existing)
        details = {**row["details"], **base}
        db.update_match(existing, row["played_on"], details, participants, played_at=row["played_at"],
                        location_id=row["location_id"] or db.location_id_for(LOCATION),
                        duration_seconds=row["duration_seconds"] or duration)
        return {**result, "match_id": existing, "created": False}
    note = "Imported from MTG Tabletop" + (" (Two-Headed Giant)" if payload.get("twoHeaded") else "")
    match_id = db.insert_match("mtg", played_on, {**base, "notes": note}, participants,
                                 location_id=db.location_id_for(LOCATION), duration_seconds=duration)
    db.link_tabletop_match(match_id, game_id)
    return {**result, "match_id": match_id}
