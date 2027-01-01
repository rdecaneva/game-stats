"""Plans for other apps (/api/v1/plans): the Ravenswood Table shows its players their Clocktower nights and saves their answers.

Every route needs a Read / Write token, also the ones that only read: a plan is private to its owner and the people invited.
The calling app says for which player it asks (player_id). It must know who is signed in there; that player's rights are checked here."""
import os
import re
import secrets
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request

from . import db
from .games import all_games


def _require_write(request: Request) -> None:
    """A Read / Write token, or the token the Ravenswood Table records games with."""
    header = request.headers.get("authorization", "")
    given = header[7:] if header.startswith("Bearer ") else ""
    env = os.environ.get("BOTC_IMPORT_TOKEN", "")
    if not ((env and secrets.compare_digest(given, env)) or db.check_api_token(given, "write")):
        raise HTTPException(status_code=401, detail="This needs a Read / Write API token")


router = APIRouter(prefix="/api/v1", dependencies=[Depends(_require_write)])
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def valid_zone(name) -> bool:
    try:
        return isinstance(name, str) and bool(name) and ZoneInfo(name) is not None
    except (KeyError, ValueError, OSError):
        return False


def starts_at(plan: dict) -> str | None:
    """The moment it starts, in UTC. None without a time or a time zone: then only the date and time as written are known."""
    if not (plan["planned_on"] and plan["planned_at"] and valid_zone(plan["time_zone"])):
        return None
    try:
        local = datetime.fromisoformat(f"{plan['planned_on']}T{plan['planned_at']}")
    except ValueError:
        return None
    return local.replace(tzinfo=ZoneInfo(plan["time_zone"])).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _name(player_id: int | None) -> dict | None:
    p = db.get_player(player_id) if player_id else None
    return {"id": p["id"], "name": p["display"]} if p else None


def _out(plan: dict) -> dict:
    return {
        "id": plan["id"], "game": plan["game"], "planned_on": plan["planned_on"], "planned_at": plan["planned_at"],
        "time_zone": plan["time_zone"], "starts_at": starts_at(plan), "notes": plan["notes"], "script": plan["script"], "lobby": plan["lobby"],
        "owner": _name(plan["owner_id"]), "storyteller": _name(plan["storyteller_id"]),
        "players": [{"id": r["player_id"], "name": r["display"], "answer": r["answer"]} for r in db.plan_roster(plan["id"]) if r["invited"]],
    }


async def _body(request: Request) -> tuple[dict, dict]:
    """The JSON body, and the player it is for."""
    if int(request.headers.get("content-length") or 0) > 100_000:
        raise HTTPException(status_code=413, detail="Too large")
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Expected a JSON object")
    pid = body.get("player_id")
    player = db.get_player(pid) if type(pid) is int else None
    if player is None:
        raise HTTPException(status_code=422, detail="Unknown player")
    return body, player


def _mine(plan_id: int, player_id: int) -> dict:
    """A plan this player may see; to anyone else it does not exist."""
    plan = db.get_plan(plan_id)
    if plan is None or not (plan["owner_id"] == player_id or plan["storyteller_id"] == player_id or db.is_invited(plan_id, player_id)):
        raise HTTPException(status_code=404, detail="Unknown plan")
    return plan


def _bad(text: str):
    raise HTTPException(status_code=422, detail=text)


def _script(value) -> dict | None:
    """{name, author, roles}: the script with its characters, as the app that sent it writes them."""
    if value is None:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("roles"), list) or not 1 <= len(value["roles"]) <= 60:
        _bad("The script is not valid")
    if not all(isinstance(r, str) and re.fullmatch(r"[a-z0-9_-]{1,40}", r) for r in value["roles"]):
        _bad("The script is not valid")
    return {"name": str(value.get("name") or "")[:60], "author": str(value.get("author") or "")[:60], "roles": value["roles"]}


def _fields(body: dict, old: dict | None) -> tuple[dict, list[int]]:
    """What to save: what was sent, and the rest as it was."""
    was = old or {"game": "botc", "planned_on": "", "planned_at": None, "time_zone": "", "notes": "", "chores": [], "food": [], "storyteller_id": None, "script": None}
    get = lambda k: body[k] if k in body else was[k]  # noqa: E731
    try:
        date.fromisoformat(get("planned_on") or "")
    except (TypeError, ValueError):
        _bad("Choose a date")
    at = get("planned_at") or None
    if at is not None and not (isinstance(at, str) and TIME.match(at)):
        _bad("The time is not valid")
    zone = get("time_zone") or ""
    if zone and not valid_zone(zone):
        _bad("The time zone is not known")
    if get("game") not in all_games():
        _bad("Unknown game")
    if old is not None:
        invited = [r["player_id"] for r in db.plan_roster(old["id"]) if r["invited"]]
    else:
        invited = []
    if "invited_ids" in body:
        ids = body["invited_ids"]
        if not isinstance(ids, list) or len(ids) > 60 or not all(type(i) is int and db.get_player(i) for i in ids):
            _bad("Someone invited is not known")
        invited = list(dict.fromkeys(ids))
    st = get("storyteller_id")
    if st is not None and not (type(st) is int and db.get_player(st)):
        _bad("The Storyteller is not known")
    return {"game": get("game"), "planned_on": get("planned_on"), "planned_at": at, "time_zone": zone, "notes": str(get("notes") or "")[:2000],
            "chores": was["chores"], "food": was["food"], "storyteller_id": st, "script": _script(get("script"))}, invited


@router.post("/players/find")
async def find_player(request: Request):
    """The player with this email, for an app where they are signed in with it. In the body, so that it is in no log."""
    try:
        body = await request.json()
        email = body.get("email") if isinstance(body, dict) else None
    except ValueError:
        email = None
    ids = db.player_ids_by_email(email) if isinstance(email, str) and email.strip() else []
    if len(ids) != 1:
        raise HTTPException(status_code=404, detail="No player has this email")
    return _name(ids[0])


@router.get("/plans")
def plans(player_id: int, game: str | None = None, since: str = ""):
    """The plans this player made or is invited to, soonest first; `since` leaves out earlier dates."""
    found = [p for p in db.list_plans(player_id, False) if (game is None or p["game"] == game) and p["planned_on"] and p["planned_on"] >= since]
    return {"plans": [_out(p) for p in sorted(found, key=lambda p: (p["planned_on"], p["planned_at"] or "", p["id"]))]}


@router.post("/plans")
async def create(request: Request):
    body, player = await _body(request)
    fields, invited = _fields(body, None)
    return _out(db.get_plan(db.save_plan(player["id"], invited_ids=invited, **fields)))


@router.put("/plans/{plan_id}")
async def change(plan_id: int, request: Request):
    """Only its owner."""
    body, player = await _body(request)
    plan = _mine(plan_id, player["id"])
    if plan["owner_id"] != player["id"]:
        raise HTTPException(status_code=403, detail="Only the host can change this plan")
    fields, invited = _fields(body, plan)
    db.save_plan(plan["owner_id"], invited_ids=invited, plan_id=plan_id, **fields)
    return _out(db.get_plan(plan_id))


@router.delete("/plans/{plan_id}")
def cancel(plan_id: int, player_id: int):
    """Only its owner. It is gone for everyone; the calling app tells them."""
    plan = _mine(plan_id, player_id)
    if plan["owner_id"] != player_id:
        raise HTTPException(status_code=403, detail="Only the host can cancel this plan")
    db.delete_plan(plan_id)
    return {"ok": True}


@router.get("/plans/{plan_id}/emails")
def emails(plan_id: int, player_id: int):
    """Where to send the invitations: the host, the Storyteller and everyone invited, asked for by the host. The only
    place where the API gives addresses. The calling app sends the emails and must not show the addresses to anyone."""
    plan = _mine(plan_id, player_id)
    if plan["owner_id"] != player_id:
        raise HTTPException(status_code=403, detail="Only the host can send invitations")
    invited = [r["player_id"] for r in db.plan_roster(plan_id) if r["invited"]]
    ids = dict.fromkeys(i for i in (plan["owner_id"], plan["storyteller_id"], *invited) if i)
    found = [p for p in map(db.get_player, ids) if p]
    return {"people": [{"id": p["id"], "name": p["display"], "email": p["email"] or ""} for p in found]}


@router.post("/plans/{plan_id}/answer")
async def answer(plan_id: int, request: Request):
    """yes, maybe or no, for the player it is asked for and nobody else."""
    body, player = await _body(request)
    _mine(plan_id, player["id"])
    if body.get("answer") not in ("yes", "maybe", "no"):
        _bad("Answer yes, maybe or no")
    if not db.is_invited(plan_id, player["id"]):
        raise HTTPException(status_code=403, detail="Not invited to this plan")
    db.set_answer(plan_id, player["id"], body["answer"])
    return _out(db.get_plan(plan_id))


@router.post("/plans/{plan_id}/lobby")
async def lobby(plan_id: int, request: Request):
    """Where the game is, once the host or the Storyteller has opened it; an empty text takes it away."""
    body, player = await _body(request)
    plan = _mine(plan_id, player["id"])
    if player["id"] not in (plan["owner_id"], plan["storyteller_id"]):
        raise HTTPException(status_code=403, detail="Only the host or the Storyteller can open the lobby")
    code = body.get("lobby")
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9-]{0,20}", code):
        _bad("The lobby is not valid")
    db.set_lobby(plan_id, code)
    return _out(db.get_plan(plan_id))
