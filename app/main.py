import json
import os
import re
import secrets
import asyncio
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import api, auth, backups, bgg, botc_import, charts, db, oidc, orbit_import, plan_api, planning_pdf, stats, tabletop_import
from .db import (
    delete_added_game,
    delete_match,
    get_setting,
    init_db,
    insert_match,
    load_matches,
    recently_played_games,
    save_added_game,
    set_setting,
    update_match,
)
from .games import all_games, get_game, seed_default_fields
from .games.base import BUILTIN_FIELDS, Game, RESERVED_FIELD_NAMES, Table
from .players import validate_player
from .ranking import assign_ranks

BASE_DIR = Path(__file__).parent


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    seed_default_fields()
    task = asyncio.create_task(backups.scheduler())
    yield
    task.cancel()


app = FastAPI(title="Game Stats", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=BASE_DIR / "templates")
# Cache-bust static assets so a deploy's CSS/JS changes show up without a hard refresh.
templates.env.globals["app_version"] = (BASE_DIR / "VERSION").read_text().strip()
templates.env.globals["asset_version"] = int((BASE_DIR / "static" / "style.css").stat().st_mtime)


def _fromjson(value):
    """Jinja filter: parse a JSON string back to Python, passing through non-strings and None."""
    if not value or not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return None


templates.env.filters["fromjson"] = _fromjson


def _minsec(ms):
    """Milliseconds as "3m 13s" (an average turn is minutes, so whole minutes alone hide too much)."""
    if not isinstance(ms, (int, float)) or ms <= 0:
        return "—"
    seconds = round(ms / 1000)
    return f"{seconds // 60}m {seconds % 60:02d}s"


def _hm(ms):
    return stats.format_duration(ms / 1000) if isinstance(ms, (int, float)) and ms > 0 else "—"


templates.env.filters["minsec"] = _minsec
templates.env.filters["hm"] = _hm


# Paths reachable without a session: the decanID sign-in routes and static files. Everyone
# else gets the sign-in page; new players arrive by signing in with decanID.
PUBLIC_PREFIXES = ("/static/", "/auth/", "/login", "/api/import/", "/api/v1/")
PUBLIC_PATTERNS: tuple = ()


def _is_public(path: str) -> bool:
    return path.startswith(PUBLIC_PREFIXES) or any(p.match(path) for p in PUBLIC_PATTERNS)


app.include_router(api.router)
app.include_router(plan_api.router)


@app.middleware("http")
async def attach_session(request: Request, call_next):
    player_id = auth.read_session(request.cookies.get(auth.COOKIE))
    request.state.player = db.get_player(player_id) if player_id else None
    if request.state.player is None and not _is_public(request.url.path):
        return templates.TemplateResponse(
            request, "login.html", {"errors": []}, status_code=401
        )
    return await call_next(request)


def _get_game(key: str) -> Game:
    game = get_game(key)
    if game is None:
        raise HTTPException(status_code=404, detail="Unknown game")
    return game


def _describe(game: Game, match: dict) -> dict:
    """Flatten a match into what the match list needs."""
    winners = [p["player"] for p in match["participants"] if p["won"]]
    seconds = match["duration_seconds"]
    return {
        "orbit": match.get("orbit"),
        "id": match["id"],
        "game_key": game.key,
        "game_name": game.name,
        "played_on": match["played_on"],
        "played_at": match["played_at"],
        "players": ", ".join(p["player"] for p in match["participants"]),
        "winner": ", ".join(winners) if winners else None,
        "details": match["details"],
        "location": match["location"],
        "duration": stats.format_duration(seconds) if seconds is not None else None,
    }


def _at_location(matches: list[dict], location_id: int | None) -> list[dict]:
    return [m for m in matches if location_id is None or m["location_id"] == location_id]


def _location_arg(location: str | None) -> int | None:
    return int(location) if location and location.isdigit() else None


def _session_cookie(response, player_id: int):
    response.set_cookie(
        auth.COOKIE,
        auth.session_value(player_id),
        httponly=True,
        secure=oidc.ORIGIN.startswith("https://"),
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )
    return response


# ---- menu and games ------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse(request, "menu.html", {})


@app.get("/games", response_class=HTMLResponse)
def games_index(request: Request, q: str = ""):
    q = q.strip()
    games = all_games()
    if q:
        needle = db.norm(q)
        matches = [g for g in games.values() if needle in db.norm(g.name)]
    else:
        recent_keys = recently_played_games(limit=10)
        matches = [games[key] for key in recent_keys if key in games]
        if not matches:
            matches = list(games.values())
    # Only search BoardGameGeek when the query has no local match, to avoid needless lookups.
    found = bgg.search(q) if q and not matches else []
    recent = [
        _describe(games[m["game"]], m) for m in load_matches(limit=10) if m["game"] in games
    ]
    return templates.TemplateResponse(
        request,
        "games.html",
        {
            "q": q,
            "games": matches,
            "found": found,
            "bgg_configured": bgg.configured(),
            "already_added": {g.bgg_id for g in games.values() if g.bgg_id},
            "recent": recent,
        },
    )


@app.post("/games/add")
async def add_game(request: Request):
    form = await request.form()
    try:
        bgg_id = int(form.get("bgg_id") or 0)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid BoardGameGeek id")
    info = bgg.fetch(bgg_id) if bgg_id else None
    name = (form.get("name") or "").strip()
    if not bgg_id or not name:
        raise HTTPException(status_code=400, detail="Missing game details")
    key = f"bgg-{bgg_id}"
    save_added_game(
        key,
        name,
        bgg_id,
        info.year if info else None,
        list(info.designers) if info else [],
        info.thumbnail if info else None,
    )
    return RedirectResponse(f"/games/{key}", status_code=303)


BGG_SYNC_INTERVAL = timedelta(days=90)


def _bgg_stale(synced_at: str | None) -> bool:
    if synced_at is None:
        return True
    return datetime.now() - datetime.fromisoformat(synced_at) > BGG_SYNC_INTERVAL


def _sync_game_from_bgg(game: Game) -> Game:
    """Refresh a BGG-added game's cached thumbnail/year/designers. No-ops without a token
    or if BGG can't be reached; the stale copy keeps showing until the next attempt."""
    info = bgg.fetch(game.bgg_id) if bgg.configured() else None
    if info is None:
        return game
    save_added_game(
        game.key, game.name, game.bgg_id, info.year, list(info.designers), info.thumbnail
    )
    return get_game(game.key)


@app.get("/games/{key}", response_class=HTMLResponse)
def game_page(request: Request, key: str, location: str | None = None):
    game = _get_game(key)
    if game.is_bgg_managed and _bgg_stale(game.synced_at):
        game = _sync_game_from_bgg(game)
    location_id = _location_arg(location)
    everything = load_matches(game.key)
    here = _at_location(everything, location_id)
    # Stats count competing players only; the match list still shows every play.
    counted = stats.scope(everything, location_id)
    scores = stats.score_rows(counted)
    tables = game.stats(counted) + [
        Table("Scores", ["Player", "Scored plays", "Low", "Average", "High"], scores)
    ]
    timed = [(m["played_on"], m["duration_seconds"]) for m in reversed(here) if m["duration_seconds"] is not None]
    chart_blocks = [
        {"title": "Play length", "svg": charts.duration_chart(timed)},
        {"title": "Average score by player", "svg": charts.score_chart(scores)},
        {"title": "Wins by player", "svg": charts.win_pie(stats.win_counts(counted), stats.colour_slots(everything))},
    ]
    return templates.TemplateResponse(
        request,
        game.template,
        {
            "game": game,
            "bgg": game.bgg_info(),
            "summary": game.summary(counted) + stats.duration_summary(here),
            "tables": tables,
            "charts": chart_blocks,
            "matches": [_describe(game, m) for m in here],
            "locations": db.list_locations(),
            "location_id": location_id,
        },
    )


@app.post("/games/{key}/sync")
def sync_game_route(request: Request, key: str):
    _require_admin(request)
    game = _get_game(key)
    if game.is_bgg_managed:
        _sync_game_from_bgg(game)
    elif game.bgg_id:
        # Code-defined games (e.g. TI4) aren't stored in the games table, so there's no
        # cached row to refresh: just force a fresh lookup past bgg.fetch's in-process cache.
        bgg.resync(game.bgg_id)
    return RedirectResponse(f"/games/{key}", status_code=303)


@app.post("/games/{key}/delete")
def delete_game_route(request: Request, key: str):
    _require_admin(request)
    game = _get_game(key)
    if not game.is_bgg_managed:
        raise HTTPException(status_code=400, detail="Only BGG-added games can be removed")
    delete_added_game(key)
    return RedirectResponse("/games", status_code=303)


# ---- game template fields (admin) -----------------------------------------

FIELD_KINDS = [
    ("text", "Text"),
    ("number", "Number"),
    ("textarea", "Text area"),
    ("select", "Dropdown"),
    ("radio", "Radio buttons"),
    ("checkbox", "Checkbox"),
    ("date", "Date"),
    ("url", "URL"),
    ("email", "Email"),
    ("table", "Table (repeating rows)"),
    ("section", "New section"),
]
MATCH_ONLY_KINDS = ("table", "section")
OPTION_KINDS = ("select", "radio", "table")


def _slugify(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")
    return slug or "field"


def _unique_field_name(game_key: str, scope: str, label: str, field_id: int | None) -> str:
    # Reserved names are always off-limits, even when that built-in is currently disabled
    # for this game: re-enabling it later must not collide with a custom field someone
    # named "Location" or "Score" in the meantime.
    existing = RESERVED_FIELD_NAMES | {
        f["name"] for f in db.list_game_fields(game_key, scope) if f["id"] != field_id
    }
    base = _slugify(label)
    name = base
    n = 2
    while name in existing:
        name = f"{base}_{n}"
        n += 1
    return name


def _parse_field_form(form, locked_scope: str | None = None) -> tuple[dict, list[str]]:
    """Validate a field form. Scope is fixed at creation (locked_scope) and never
    changes after: match/player details are stored in different places entirely,
    so moving a field between scopes would orphan any values already recorded."""
    errors: list[str] = []
    scope = locked_scope or (form.get("scope") if form.get("scope") in ("match", "player") else None)
    label = (form.get("label") or "").strip()
    kind = form.get("kind") or ""
    if not label:
        errors.append("Title is required.")
    if kind not in dict(FIELD_KINDS):
        errors.append("Choose a field type.")
    if scope is None:
        errors.append("Unknown scope.")
    if kind in MATCH_ONLY_KINDS and scope != "match":
        errors.append(f"{dict(FIELD_KINDS).get(kind, kind)} fields can only be added to the match, not per player.")
    options = [o.strip() for o in (form.get("options") or "").splitlines() if o.strip()]
    if kind in OPTION_KINDS and not options:
        errors.append("List at least one option, one per line.")
    required = form.get("required") == "1"
    return {
        "scope": scope, "label": label, "kind": kind, "options": options, "required": required,
    }, errors


def _is_ajax(request: Request) -> bool:
    return request.headers.get("X-Requested-With") == "fetch"


@app.post("/games/{key}/template/new")
async def create_game_field(request: Request, key: str):
    _require_admin(request)
    _get_game(key)
    form = await request.form()
    fields, errors = _parse_field_form(form)
    if errors:
        if _is_ajax(request):
            return JSONResponse({"errors": errors}, status_code=422)
        raise HTTPException(status_code=422, detail="; ".join(errors))
    name = _unique_field_name(key, fields["scope"], fields["label"], None)
    db.save_game_field(
        key, fields["scope"], name, fields["label"], fields["kind"], fields["options"], fields["required"]
    )
    if _is_ajax(request):
        return JSONResponse({"ok": True})
    return RedirectResponse(f"/games/{key}/new", status_code=303)


@app.post("/games/{key}/template/{field_id}/edit")
async def update_game_field(request: Request, key: str, field_id: int):
    _require_admin(request)
    _get_game(key)
    field = db.get_game_field(field_id)
    if field is None or field["game_key"] != key:
        raise HTTPException(status_code=404, detail="Unknown field")
    form = await request.form()
    fields, errors = _parse_field_form(form, locked_scope=field["scope"])
    if errors:
        if _is_ajax(request):
            return JSONResponse({"errors": errors}, status_code=422)
        raise HTTPException(status_code=422, detail="; ".join(errors))
    # name is fixed at creation: matches already recorded are keyed by it, so it never changes.
    db.save_game_field(
        key, field["scope"], field["name"], fields["label"], fields["kind"], fields["options"],
        fields["required"], field_id=field_id,
    )
    if _is_ajax(request):
        return JSONResponse({"ok": True})
    return RedirectResponse(f"/games/{key}/new", status_code=303)


@app.post("/games/{key}/template/{field_id}/delete")
def delete_game_field_route(request: Request, key: str, field_id: int):
    _require_admin(request)
    field = db.get_game_field(field_id)
    if field is None or field["game_key"] != key:
        raise HTTPException(status_code=404, detail="Unknown field")
    db.delete_game_field(field_id)
    return RedirectResponse(f"/games/{key}/new", status_code=303)


@app.post("/games/{key}/template/{field_id}/move")
async def move_game_field_route(request: Request, key: str, field_id: int):
    _require_admin(request)
    field = db.get_game_field(field_id)
    form = await request.form()
    direction = form.get("direction")
    if field is None or field["game_key"] != key or direction not in ("up", "down"):
        raise HTTPException(status_code=404, detail="Unknown field")
    db.move_game_field(field_id, direction)
    return RedirectResponse(f"/games/{key}/new", status_code=303)


@app.post("/games/{key}/builtins/{name}/toggle")
def toggle_builtin_field(request: Request, key: str, name: str):
    """Turn one of the optional built-ins (location, length, score, guest, non-competing)
    on or off for this game. On: add its row. Off: remove it, same as deleting any other
    field — past matches keep whatever they already recorded in their dedicated column."""
    _require_admin(request)
    _get_game(key)
    spec = BUILTIN_FIELDS.get(name)
    if spec is None:
        raise HTTPException(status_code=404, detail="Unknown built-in field")
    existing = next(
        (f for f in db.list_game_fields(key, spec["scope"]) if f["name"] == name), None
    )
    if existing:
        db.delete_game_field(existing["id"])
    else:
        db.save_game_field(key, spec["scope"], name, spec["label"], "builtin", [], False)
    if _is_ajax(request):
        return JSONResponse({"ok": True})
    return RedirectResponse(f"/games/{key}/new", status_code=303)


@app.get("/games/{key}/matches/{match_id}", response_class=HTMLResponse)
def match_page(request: Request, key: str, match_id: int):
    game = _get_game(key)
    found = load_matches(game.key, match_id=match_id)
    if not found:
        raise HTTPException(status_code=404, detail="Unknown play")
    match = found[0]
    # Ranked players first (1st, 2nd, ...), then non-players and anyone without a rank.
    rows = sorted(match["participants"], key=lambda p: (p["rank"] is None, p["rank"] or 0, p["player"]))
    return templates.TemplateResponse(
        request,
        "match.html",
        {"game": game, "match": _describe(game, match), "rows": rows},
    )


def _render_form(
    request: Request,
    game: Game,
    values: dict,
    errors: list[str],
    status: int = 200,
    action: str | None = None,
    heading: str | None = None,
    cancel_url: str | None = None,
):
    matches = load_matches(game.key)
    suggestions = game.suggestions(matches)
    # The player picker offers every player record, not just names seen in matches.
    suggestions["player"] = [p["display"] for p in db.list_players()]
    suggestions["location"] = [loc["name"] for loc in db.list_locations()]
    # Admins edit the template right on this form: map field name -> db id for the
    # custom (admin-added) fields only, so built-in code-defined fields stay read-only.
    field_ids: dict[str, int] = {}
    if request.state.player and request.state.player["is_admin"]:
        field_ids = {f["name"]: f["id"] for f in db.list_game_fields(game.key)}
    return templates.TemplateResponse(
        request,
        "new_match.html",
        {
            "game": game,
            "values": values,
            "errors": errors,
            "today": date.today().isoformat(),
            "suggestions": suggestions,
            "action": action,
            "heading": heading,
            "cancel_url": cancel_url,
            "field_ids": field_ids,
            "field_kinds": FIELD_KINDS,
            "match_only_kinds": MATCH_ONLY_KINDS,
            "option_kinds": OPTION_KINDS,
        },
        status_code=status,
    )


def _match_to_values(match: dict) -> dict:
    """Flatten a loaded match back into the match form's field names, for editing."""
    values: dict = {
        "played_on": match["played_on"],
        "played_at": match["played_at"] or "",
        "location": match["location"] or "",
        **match["details"],
    }
    if match["duration_seconds"] is not None:
        values["duration_minutes"] = f"{match['duration_seconds'] / 60:.1f}"
    for i, p in enumerate(match["participants"]):
        values[f"player_{i}_name"] = p["player"]
        if p["player_id"] is None:
            values[f"player_{i}_guest"] = "1"
        if not p["is_player"]:
            values[f"player_{i}_nonplayer"] = "1"
        if p["won"]:
            values[f"player_{i}_winner"] = "1"
        if p["score"] is not None:
            values[f"player_{i}_score"] = p["score"]
        for k, v in p["details"].items():
            values[f"player_{i}_{k}"] = v
    return values


def _carry_forward_disabled_fields(
    game: Game, old_participants: list[dict] | None, participants: list[dict]
) -> None:
    """A disabled built-in has no input on the form, so re-submitting it would otherwise
    wipe out whatever that participant already had. Paired up by row order (only matters
    on edit, where old_participants is the match's current rows)."""
    if old_participants is None:
        return
    enabled = game.enabled_builtins
    for old, new in zip(old_participants, participants):
        if "score" not in enabled:
            new["score"] = old["score"]
        if "nonplayer" not in enabled:
            new["is_player"] = old["is_player"]
        if "guest" not in enabled:
            new["guest"] = old["player_id"] is None


def _parse_match_form(
    game: Game, form, old_participants: list[dict] | None = None
) -> tuple[str, str | None, dict, list[dict], int | None, list[str]]:
    """Validate a submitted match form. Shared by create and edit."""
    errors: list[str] = []
    played_on = (form.get("played_on") or "").strip() or date.today().isoformat()
    try:
        date.fromisoformat(played_on)
    except ValueError:
        errors.append("Date is not valid.")
    played_at = (form.get("played_at") or "").strip() or None

    details, participants, parse_errors = game.parse_form(form)
    errors += parse_errors
    _carry_forward_disabled_fields(game, old_participants, participants)
    duration, duration_error = _duration_seconds(form)
    if duration_error:
        errors.append(duration_error)
    for p in participants:
        if p["guest"]:
            # Guests take part in the play but have no profile; the typed name is their label.
            p["player_id"] = None
            continue
        ids = db.find_player_ids_by_label(p["player"])
        if not ids:
            errors.append(f"No player called “{p['player']}”. Add them under Players first, or tick Guest.")
        elif len(ids) > 1:
            errors.append(f"More than one player is called “{p['player']}”. Give them distinct nicknames.")
        else:
            p["player_id"] = ids[0]
    return played_on, played_at, details, participants, duration, errors


def _require_admin(request: Request) -> None:
    viewer = request.state.player
    if viewer is None or not viewer["is_admin"]:
        raise HTTPException(status_code=403, detail="Only admins can do that")


def _duration_seconds(form) -> tuple[int | None, str | None]:
    """Seconds from the timer (duration_seconds), or typed minutes (duration_minutes)."""
    try:
        if (form.get("duration_seconds") or "").strip():
            seconds = int(form.get("duration_seconds"))
        elif (form.get("duration_minutes") or "").strip():
            seconds = round(float(form.get("duration_minutes")) * 60)
        else:
            return None, None
    except ValueError:
        return None, "Duration must be a number of minutes."
    if seconds < 0:
        return None, "Duration can't be negative."
    return seconds, None


@app.get("/games/{key}/new", response_class=HTMLResponse)
def new_match_form(request: Request, key: str):
    return _render_form(request, _get_game(key), {}, [])


@app.post("/games/{key}/new")
async def create_match(request: Request, key: str):
    game = _get_game(key)
    form = await request.form()
    values = {k: form.get(k) for k in form.keys()}

    played_on, played_at, details, participants, duration, errors = _parse_match_form(game, form)
    if errors:
        return _render_form(request, game, values, errors, status=422)

    assign_ranks(participants)
    insert_match(
        game.key,
        played_on,
        details,
        participants,
        played_at=played_at,
        location_id=db.location_id_for(form.get("location") or ""),
        duration_seconds=duration,
    )
    return RedirectResponse(f"/games/{game.key}", status_code=303)


@app.get("/games/{key}/matches/{match_id}/edit", response_class=HTMLResponse)
def edit_match_form(request: Request, key: str, match_id: int):
    _require_admin(request)
    game = _get_game(key)
    found = load_matches(game.key, match_id=match_id)
    if not found:
        raise HTTPException(status_code=404, detail="Unknown play")
    return _render_form(
        request,
        game,
        _match_to_values(found[0]),
        [],
        action=f"/games/{game.key}/matches/{match_id}/edit",
        heading="Edit Log Entry",
        cancel_url=f"/games/{game.key}/matches/{match_id}",
    )


@app.post("/games/{key}/matches/{match_id}/edit")
async def update_match_route(request: Request, key: str, match_id: int):
    _require_admin(request)
    game = _get_game(key)
    found = load_matches(game.key, match_id=match_id)
    if not found:
        raise HTTPException(status_code=404, detail="Unknown play")
    current = found[0]
    form = await request.form()
    values = {k: form.get(k) for k in form.keys()}

    played_on, played_at, details, participants, duration, errors = _parse_match_form(
        game, form, old_participants=current["participants"]
    )
    if errors:
        return _render_form(
            request,
            game,
            values,
            errors,
            status=422,
            action=f"/games/{game.key}/matches/{match_id}/edit",
            heading="Edit Log Entry",
            cancel_url=f"/games/{game.key}/matches/{match_id}",
        )

    assign_ranks(participants)
    # Disabled built-ins have no input on the form; keep what the match already had
    # instead of letting an absent field null it out.
    location_id = (
        db.location_id_for(form.get("location") or "")
        if "location" in game.enabled_builtins else current["location_id"]
    )
    duration_seconds = duration if "duration" in game.enabled_builtins else current["duration_seconds"]
    update_match(
        match_id,
        played_on,
        details,
        participants,
        played_at=played_at,
        location_id=location_id,
        duration_seconds=duration_seconds,
    )
    return RedirectResponse(f"/games/{game.key}/matches/{match_id}", status_code=303)


@app.post("/games/{key}/matches/{match_id}/delete")
def delete_match_route(request: Request, key: str, match_id: int):
    _require_admin(request)
    _get_game(key)
    delete_match(key, match_id)
    return RedirectResponse(f"/games/{key}", status_code=303)


# ---- locations -------------------------------------------------------------

DEFAULT_LOCATION_TYPES = ("House", "Business", "Other")


def location_types(keep: str = "") -> list[str]:
    """The admin-edited list of location types; `keep` is a location's current type, so
    a type removed from the list still shows on locations that already use it."""
    raw = db.get_setting("location_types")
    types = DEFAULT_LOCATION_TYPES if raw is None else [t for t in raw.split("\n") if t]
    types = list(types)
    if keep and keep not in types:
        types.append(keep)
    return types


@app.get("/locations/types", response_class=HTMLResponse)
def location_types_form(request: Request):
    _require_admin(request)
    return templates.TemplateResponse(
        request, "location_types.html", {"types_text": "\n".join(location_types())}
    )


@app.post("/locations/types")
async def save_location_types(request: Request):
    _require_admin(request)
    form = await request.form()
    seen: dict[str, str] = {}
    for line in (form.get("types") or "").splitlines():
        name = " ".join(line.split())
        if name:
            seen.setdefault(name.casefold(), name)
    db.set_setting("location_types", "\n".join(seen.values()))
    return RedirectResponse("/locations", status_code=303)


@app.get("/locations", response_class=HTMLResponse)
def locations_list(request: Request):
    _require_admin(request)
    return templates.TemplateResponse(request, "locations.html", {"locations": db.list_locations()})


def _map_embed_url(values: dict) -> str | None:
    """A keyless Google Maps embed for the address, or None without enough to search for."""
    parts = [values.get(k) for k in ("name", "street", "city", "region", "postal_code")]
    query = ", ".join(p for p in parts if p)
    if not any(values.get(k) for k in ("street", "city", "postal_code")):
        return None
    return f"https://maps.google.com/maps?q={quote(query)}&output=embed"


def _render_location_form(request, values, errors, title, action, status=200):
    return templates.TemplateResponse(
        request,
        "location_form.html",
        {
            "values": values,
            "errors": errors,
            "title": title,
            "action": action,
            "types": location_types(values.get("type") or ""),
            "map_url": _map_embed_url(values),
        },
        status_code=status,
    )


@app.get("/locations/new", response_class=HTMLResponse)
def new_location_form(request: Request):
    _require_admin(request)
    return _render_location_form(request, {}, [], "New location", "/locations/new")


@app.post("/locations/new")
async def create_location(request: Request):
    _require_admin(request)
    form = await request.form()
    fields = {k: form.get(k) for k in form.keys()}
    location_id, error = db.save_location(fields)
    if error:
        return _render_location_form(request, fields, [error], "New location", "/locations/new", status=422)
    return RedirectResponse("/locations", status_code=303)


@app.get("/locations/{location_id}/edit", response_class=HTMLResponse)
def edit_location_form(request: Request, location_id: int):
    _require_admin(request)
    location = db.get_location(location_id)
    if location is None:
        raise HTTPException(status_code=404, detail="Unknown location")
    return _render_location_form(
        request, location, [], "Edit location", f"/locations/{location_id}/edit"
    )


@app.post("/locations/{location_id}/edit")
async def update_location(request: Request, location_id: int):
    _require_admin(request)
    if db.get_location(location_id) is None:
        raise HTTPException(status_code=404, detail="Unknown location")
    form = await request.form()
    fields = {k: form.get(k) for k in form.keys()}
    _, error = db.save_location(fields, location_id=location_id)
    if error:
        return _render_location_form(
            request, fields, [error], "Edit location", f"/locations/{location_id}/edit", status=422
        )
    return RedirectResponse("/locations", status_code=303)


@app.post("/locations/{location_id}/delete")
def delete_location_route(request: Request, location_id: int):
    _require_admin(request)
    if db.get_location(location_id) is None:
        raise HTTPException(status_code=404, detail="Unknown location")
    db.delete_location(location_id)
    return RedirectResponse("/locations", status_code=303)


# ---- players -------------------------------------------------------------

@app.get("/players", response_class=HTMLResponse)
def players_list(request: Request, q: str = ""):
    needle = db.norm(q)
    players = [p for p in db.list_players() if needle in db.norm(p["display"])]
    return templates.TemplateResponse(
        request, "players.html", {"players": players, "q": q, "admin_count": db.admin_count()}
    )


def _render_player_form(request, values, errors, title, action, status=200):
    return templates.TemplateResponse(
        request,
        "player_form.html",
        {"values": values, "errors": errors, "title": title, "action": action, "admin_count": db.admin_count()},
        status_code=status,
    )


@app.get("/players/new", response_class=HTMLResponse)
def new_player_form(request: Request):
    return _render_player_form(request, {}, [], "New player", "/players/new")


@app.post("/players/new")
async def create_player(request: Request):
    form = await request.form()
    fields, errors = validate_player(form)
    if errors:
        values = {k: form.get(k) for k in form.keys()}
        return _render_player_form(request, values, errors, "New player", "/players/new", 422)
    player_id = db.save_player(fields)
    return RedirectResponse(f"/players/{player_id}", status_code=303)


def _require_editor(request: Request, player_id: int) -> dict:
    """Players edit their own record; admins may edit anyone's."""
    viewer = request.state.player
    if viewer is None:
        raise HTTPException(status_code=401, detail="Log in to edit player details")
    if viewer["id"] != player_id and not viewer["is_admin"]:
        raise HTTPException(status_code=403, detail="You can only edit your own details")
    player = db.get_player(player_id)
    if player is None:
        raise HTTPException(status_code=404, detail="Unknown player")
    return player


@app.get("/players/{player_id}/edit", response_class=HTMLResponse)
def edit_player_form(request: Request, player_id: int):
    player = _require_editor(request, player_id)
    return _render_player_form(
        request, player, [], "Edit player", f"/players/{player_id}/edit"
    )


@app.post("/players/{player_id}/edit")
async def update_player(request: Request, player_id: int):
    _require_editor(request, player_id)
    form = await request.form()
    fields, errors = validate_player(form, player_id=player_id)
    if errors:
        values = {k: form.get(k) for k in form.keys()}
        return _render_player_form(
            request, values, errors, "Edit player", f"/players/{player_id}/edit", 422
        )
    db.save_player(fields, player_id=player_id)
    return RedirectResponse(f"/players/{player_id}", status_code=303)


@app.post("/players/{player_id}/force-link")
async def force_link_player(request: Request, player_id: int):
    _require_admin(request)
    if db.get_player(player_id) is None:
        raise HTTPException(status_code=404, detail="Player not found")
    form = await request.form()
    error = db.set_forced_link(player_id, str(form.get("decanid_email") or ""))
    if error:
        player = db.get_player(player_id)
        return _render_player_form(
            request, player, [error], "Edit player", f"/players/{player_id}/edit", 422
        )
    return RedirectResponse(f"/players/{player_id}/edit", status_code=303)


@app.post("/players/{player_id}/delete")
def delete_player_route(request: Request, player_id: int):
    viewer = request.state.player
    if viewer is None or not viewer["is_admin"]:
        raise HTTPException(status_code=403, detail="Only admins can delete players")
    target = db.get_player(player_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Unknown player")
    if target["is_admin"] and db.admin_count() <= 1:
        raise HTTPException(status_code=422, detail="There must always be at least one admin")
    db.delete_player(player_id)
    response = RedirectResponse("/players", status_code=303)
    if viewer["id"] == player_id:
        # Deleting your own account ends your session with it.
        response.delete_cookie(auth.COOKIE)
    return response


def _player_summary(player_id: int, matches: list[dict]) -> tuple[list, list, list]:
    """Overall numbers, per-game rows, and this player's matches (newest first)."""
    games = all_games()
    per_game: dict[str, list[int]] = {}
    history: list[dict] = []
    for m in matches:
        game = games.get(m["game"])
        mine = next((p for p in m["participants"] if p["player_id"] == player_id), None)
        if game is None or mine is None:
            continue
        counts = per_game.setdefault(game.key, [0, 0])
        counts[0] += 1
        counts[1] += int(mine["won"])
        history.append(_describe(game, m))

    def rate(games: int, wins: int) -> str:
        return f"{wins / games:.0%}" if games else "—"

    total = sum(c[0] for c in per_game.values())
    wins = sum(c[1] for c in per_game.values())
    summary = [
        ("Matches played", str(total)),
        ("Wins", str(wins)),
        ("Win rate", rate(total, wins)),
    ]
    game_rows = [
        [games[key].name, count, won, rate(count, won)]
        for key, (count, won) in sorted(per_game.items(), key=lambda kv: -kv[1][0])
    ]
    return summary, game_rows, history


@app.get("/players/{player_id}", response_class=HTMLResponse)
def player_page(request: Request, player_id: int, location: str | None = None):
    player = db.get_player(player_id)
    if player is None:
        raise HTTPException(status_code=404, detail="Unknown player")

    viewer = request.state.player
    is_owner = viewer is not None and viewer["id"] == player_id
    is_admin = viewer is not None and viewer["is_admin"]
    can_see_private = is_owner or is_admin
    # Contact details stay hidden from visitors unless the player has chosen to show them.
    # The player and admins always see them.
    contact = {
        "email": player["email"] if can_see_private or player["show_email"] else None,
        "phone": (player["phone"] if can_see_private or player["show_phone"] else None),
    }
    location_id = _location_arg(location)
    matches = stats.scope(load_matches(), location_id)
    summary, game_rows, history = _player_summary(player_id, matches)
    return templates.TemplateResponse(
        request,
        "player.html",
        {
            "player": player,
            "is_owner": is_owner,
            "can_edit": can_see_private,
            "contact": contact,
            "notes": player["notes"] if can_see_private else None,
            "summary": summary,
            "game_rows": game_rows,
            "history": history,
            "locations": db.list_locations(),
            "location_id": location_id,
        },
    )


# ---- import from Orbit -----------------------------------------------------

@app.post("/api/import/orbit")
async def import_from_orbit(request: Request):
    """Orbit's server posts a finished game here. Authenticated by a shared bearer token, not a
    browser session (the only route outside sign-in that skips it, hence the /api/import/ prefix)."""
    expected = os.environ.get("ORBIT_IMPORT_TOKEN", "")
    header = request.headers.get("authorization", "")
    given = header[7:] if header.startswith("Bearer ") else ""
    if not ((expected and secrets.compare_digest(given, expected)) or db.check_api_token(given, "write")):
        if not expected and not any(t["scope"] == "write" for t in db.list_api_tokens()):
            raise HTTPException(status_code=503, detail="Orbit import is not configured")
        raise HTTPException(status_code=401, detail="Invalid import token")
    if int(request.headers.get("content-length") or 0) > 1_000_000:
        raise HTTPException(status_code=413, detail="Payload too large")
    try:
        result = orbit_import.import_game(await request.json())
    except (ValueError, orbit_import.BadPayload) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {**result, "url": f"{oidc.ORIGIN}/games/ti4/matches/{result['match_id']}"}


@app.post("/api/import/mtg-tabletop")
async def import_from_mtg_tabletop(request: Request, dry_run: bool = False):
    """The MTG Tabletop server posts each finished game here. Same bearer-token scheme as the Orbit import,
    with its own token. ?dry_run=1 reports what would happen and writes nothing."""
    # either a read/write token made on the Admin page (any name), or the MTG_TABLETOP_IMPORT_TOKEN environment value
    header = request.headers.get("authorization", "")
    given = header[7:] if header.startswith("Bearer ") else ""
    expected = os.environ.get("MTG_TABLETOP_IMPORT_TOKEN", "")
    if not ((expected and secrets.compare_digest(given, expected)) or db.check_api_token(given, "write")):
        if not expected and not any(t["scope"] == "write" for t in db.list_api_tokens()):
            raise HTTPException(status_code=503, detail="MTG Tabletop import is not configured")
        raise HTTPException(status_code=401, detail="Invalid import token")
    if int(request.headers.get("content-length") or 0) > 1_000_000:
        raise HTTPException(status_code=413, detail="Payload too large")
    try:
        result = tabletop_import.import_game(await request.json(), dry_run=dry_run)
    except (ValueError, tabletop_import.BadPayload) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {**result, "url": f"{oidc.ORIGIN}/games/mtg/matches/{result['match_id']}" if result.get("match_id") else None}


@app.post("/api/import/botc")
async def import_from_botc(request: Request, dry_run: bool = False):
    """The Ravenswood Table (Blood on the Clocktower) server posts each finished game here. Authenticated by a
    Read / Write token from Admin -> API tokens, or the BOTC_IMPORT_TOKEN environment value."""
    header = request.headers.get("authorization", "")
    given = header[7:] if header.startswith("Bearer ") else ""
    expected = os.environ.get("BOTC_IMPORT_TOKEN", "")
    if not ((expected and secrets.compare_digest(given, expected)) or db.check_api_token(given, "write")):
        if not expected and not any(t["scope"] == "write" for t in db.list_api_tokens()):
            raise HTTPException(status_code=503, detail="Blood on the Clocktower import is not configured")
        raise HTTPException(status_code=401, detail="Invalid import token")
    if int(request.headers.get("content-length") or 0) > 1_000_000:
        raise HTTPException(status_code=413, detail="Payload too large")
    try:
        result = botc_import.import_game(await request.json(), dry_run=dry_run)
    except (ValueError, botc_import.BadPayload) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {**result, "url": f"{oidc.ORIGIN}/games/botc/matches/{result['match_id']}" if result.get("match_id") else None}


# ---- login (decanID) -----------------------------------------------------

def _login_page(request: Request, errors: list[str], status_code: int = 401):
    return templates.TemplateResponse(request, "login.html", {"errors": errors}, status_code=status_code)


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return _login_page(request, [], 200)


@app.get("/auth/login")
def sso_login(request: Request):
    try:
        url, flow = oidc.begin()
    except Exception:
        return _login_page(request, ["decanID can't be reached right now. Try again shortly."], 502)
    response = RedirectResponse(url, status_code=303)
    response.set_cookie(
        auth.FLOW_COOKIE, auth.sign_blob(flow, 600), max_age=600, httponly=True,
        secure=oidc.ORIGIN.startswith("https://"), samesite="lax",
    )
    return response


@app.get("/auth/callback")
def sso_callback(request: Request, code: str = "", state: str = "", error: str = ""):
    flow = auth.read_blob(request.cookies.get(auth.FLOW_COOKIE))
    if error or not code or flow is None or not secrets.compare_digest(state, flow["state"]):
        return _login_page(request, ["That sign-in didn't complete. Please try again."])
    try:
        claims = oidc.complete(code, flow)
    except oidc.SignInError as exc:
        return _login_page(request, [str(exc)])
    except Exception:
        return _login_page(request, ["That sign-in couldn't be verified. Please try again."])
    groups = set(claims.get("groups") or [])
    if not groups & {oidc.ADMIN_GROUP, oidc.USER_GROUP}:
        return _login_page(request, ["Your decanID account doesn't have access to Game Stats."], 403)
    # A first sign-in is matched to a player by email, so decanID must have verified it.
    email = claims.get("email") or ""
    first, last = oidc.names({**claims, "email": email or "unknown@invalid"})
    verified = bool(email) and claims.get("email_verified") is True
    player_id = db.sso_player(
        claims["iss"], claims["sub"], email if verified else "", (first, last), oidc.ADMIN_GROUP in groups
    )
    if player_id is None:
        return _login_page(request, [
            "Verify your email address with decanID, then sign in again. "
            "If this email already belongs to another account, ask an admin for help."
        ], 403)
    response = _session_cookie(RedirectResponse("/", status_code=303), player_id)
    response.delete_cookie(auth.FLOW_COOKIE)
    return response


@app.post("/logout")
def logout():
    response = RedirectResponse(oidc.logout_url(), status_code=303)
    response.delete_cookie(auth.COOKIE)
    return response


# ---- admin: BoardGameGeek key ---------------------------------------------

def _admin_page(request: Request, saved: bool = False, new_token: str | None = None, token_name: str = ""):
    if get_setting("bgg_api_token"):
        token_source = "database"
    elif os.environ.get("BGG_API_TOKEN"):
        token_source = "environment"
    else:
        token_source = None
    return templates.TemplateResponse(
        request,
        "admin.html",
        {
            "token_source": token_source, "saved": saved, "backup": _backup_context(), "api_tokens": db.list_api_tokens(),
            "new_token": new_token, "token_name": token_name,
            "env_api_token": bool(os.environ.get("STATS_API_TOKEN")),
        },
    )


def _backup_context() -> dict:
    return {
        **backups.settings(),
        "configured": backups.configured(),
        "snapshots": backups.list_backups()[:15],
        "server_time": datetime.now().strftime("%H:%M"),
    }


@app.post("/admin/backups/schedule")
async def save_backup_schedule(request: Request):
    _require_admin(request)
    form = await request.form()
    error = backups.save_settings(
        form.get("enabled") == "on", (form.get("time") or "").strip(), (form.get("keep_days") or "").strip()
    )
    if error:
        raise HTTPException(status_code=422, detail=error)
    return RedirectResponse("/admin?saved=true", status_code=303)


@app.post("/admin/backups/run")
async def run_backup_now(request: Request):
    _require_admin(request)
    await asyncio.to_thread(backups.run_now)
    return RedirectResponse("/admin", status_code=303)


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request, saved: bool = False):
    _require_admin(request)
    return _admin_page(request, saved)


@app.post("/admin/api-tokens", response_class=HTMLResponse)
async def create_api_token_route(request: Request):
    _require_admin(request)
    form = await request.form()
    name = str(form.get("name") or "").strip()
    permission = str(form.get("permission") or "read")
    if permission not in db.API_TOKEN_PERMISSIONS:
        raise HTTPException(status_code=422, detail="Unknown permission.")
    token = db.create_api_token(name, request.state.player["id"], permission)
    # Rendered straight from this response, never redirected, so the token isn't put in a URL.
    response = _admin_page(request, new_token=token, token_name=name)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/admin/api-tokens/{token_id}/revoke")
def revoke_api_token_route(request: Request, token_id: int):
    _require_admin(request)
    db.revoke_api_token(token_id)
    return RedirectResponse("/admin?saved=true", status_code=303)


# ---- planning --------------------------------------------------------------

def _get_plan_or_404(plan_id: int) -> dict:
    plan = db.get_plan(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="Unknown plan")
    return plan


def _require_plan_view(request: Request, plan_id: int) -> dict:
    """Owner, admins, invited players, and anyone granted access via the permissions
    list can see a plan. Everyone else gets a 404, same as if it didn't exist —
    a plan is never exposed to anyone outside it."""
    plan = _get_plan_or_404(plan_id)
    viewer = request.state.player
    visible = viewer and (
        viewer["is_admin"]
        or plan["owner_id"] == viewer["id"]
        or plan["storyteller_id"] == viewer["id"]
        or db.is_invited(plan_id, viewer["id"])
        or db.has_plan_access(plan_id, viewer["id"])
    )
    if not visible:
        raise HTTPException(status_code=404, detail="Unknown plan")
    return plan


def _require_plan_edit(request: Request, plan_id: int) -> dict:
    """Only the owner and admins can edit a plan's details, roster, chores and food."""
    plan = _get_plan_or_404(plan_id)
    viewer = request.state.player
    if not (viewer and (viewer["is_admin"] or plan["owner_id"] == viewer["id"])):
        raise HTTPException(status_code=404, detail="Unknown plan")
    return plan


def _describe_plan(plan: dict, games: dict) -> dict:
    game = games.get(plan["game"])
    roster = db.plan_roster(plan["id"])
    return {
        **plan,
        "game_name": game.name if game else plan["game"],
        "invited_count": sum(1 for r in roster if r["invited"]),
        "confirmed_count": sum(1 for r in roster if r["confirmed"]),
    }


def _parse_table_rows(raw) -> list[dict]:
    try:
        rows = json.loads(raw) if raw else []
    except ValueError:
        rows = []
    return [row for row in rows if any((v or "").strip() for v in row.values())]


def _resolve_invited_names(names: list[str]) -> tuple[list[int], list[str]]:
    """Each row's typed player name -> a player id, same lookup the match form uses."""
    errors: list[str] = []
    ids: list[int] = []
    for name in (n.strip() for n in names):
        if not name:
            continue
        found = db.find_player_ids_by_label(name)
        if not found:
            # Someone new to the app: add them now; an admin can fill in their email later.
            ids.append(db.create_unlinked_player(name))
        elif len(found) > 1:
            errors.append(f"More than one player is called “{name}”. Give them distinct nicknames.")
        else:
            ids.append(found[0])
    return ids, errors


def _parse_plan_form(form) -> tuple[dict, list[int], list[int], list[str]]:
    errors: list[str] = []
    game = form.get("game") or ""
    if game not in all_games():
        errors.append("Choose a game.")
    planned_on = (form.get("planned_on") or "").strip()
    if not planned_on:
        errors.append("Date is required.")
    else:
        try:
            date.fromisoformat(planned_on)
        except ValueError:
            errors.append("Date is not valid.")
    fields = {
        "game": game,
        "planned_on": planned_on,
        "planned_at": (form.get("planned_at") or "").strip() or None,
        "notes": (form.get("notes") or "").strip(),
        "chores": _parse_table_rows(form.get("chores")),
        "food": _parse_table_rows(form.get("food")),
    }
    if plan_api.valid_zone(form.get("time_zone")):
        fields["time_zone"] = form["time_zone"]
    invited_ids, name_errors = _resolve_invited_names(form.getlist("invited_name"))
    errors += name_errors
    access_ids = [int(v) for v in form.getlist("access") if v.isdigit()]
    return fields, invited_ids, access_ids, errors


def _render_plan_form(
    request, values, errors, title, action, status=200, invited_names=None, access_ids=None
):
    return templates.TemplateResponse(
        request,
        "plan_form.html",
        {
            "values": values,
            "errors": errors,
            "title": title,
            "action": action,
            "games": all_games(),
            "players": db.list_players(),
            "invited_names": invited_names or [],
            "access_ids": set(access_ids or []),
        },
        status_code=status,
    )


@app.get("/planning", response_class=HTMLResponse)
def planning_list(request: Request):
    viewer = request.state.player
    games = all_games()
    plans = [_describe_plan(p, games) for p in db.list_plans(viewer["id"], viewer["is_admin"])]
    return templates.TemplateResponse(request, "planning.html", {"plans": plans})


@app.get("/planning/new", response_class=HTMLResponse)
def new_plan_form(request: Request):
    return _render_plan_form(request, {}, [], "New plan", "/planning/new")


@app.post("/planning/new")
async def create_plan(request: Request):
    viewer = request.state.player
    form = await request.form()
    fields, invited_ids, access_ids, errors = _parse_plan_form(form)
    if errors:
        values = {k: form.get(k) for k in form.keys()}
        names = form.getlist("invited_name")
        return _render_plan_form(
            request, values, errors, "New plan", "/planning/new", 422, names, access_ids
        )
    plan_id = db.save_plan(viewer["id"], invited_ids=invited_ids, **fields)
    db.set_plan_access(plan_id, access_ids)
    return RedirectResponse(f"/planning/{plan_id}", status_code=303)


@app.get("/planning/{plan_id}", response_class=HTMLResponse)
def plan_page(request: Request, plan_id: int):
    plan = _require_plan_view(request, plan_id)
    viewer = request.state.player
    games = all_games()
    game = games.get(plan["game"])
    return templates.TemplateResponse(
        request,
        "plan.html",
        {
            "plan": plan,
            "game_name": game.name if game else plan["game"],
            "roster": db.plan_roster(plan_id),
            "can_edit": viewer["is_admin"] or plan["owner_id"] == viewer["id"],
            "viewer_id": viewer["id"],
        },
    )


@app.get("/planning/{plan_id}/export.pdf")
def export_plan_pdf(request: Request, plan_id: int):
    plan = _require_plan_view(request, plan_id)
    game = all_games().get(plan["game"])
    game_name = game.name if game else plan["game"]
    pdf = planning_pdf.build(plan, game_name, db.plan_roster(plan_id))
    filename = f"{_slugify(game_name)}-plan-{plan_id}.pdf"
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/planning/{plan_id}/edit", response_class=HTMLResponse)
def edit_plan_form(request: Request, plan_id: int):
    plan = _require_plan_edit(request, plan_id)
    values = {
        "game": plan["game"],
        "planned_on": plan["planned_on"],
        "planned_at": plan["planned_at"] or "",
        "notes": plan["notes"],
        "chores": json.dumps(plan["chores"]),
        "food": json.dumps(plan["food"]),
        "time_zone": plan["time_zone"],
    }
    invited_names = [r["display"] for r in db.plan_roster(plan_id) if r["invited"]]
    return _render_plan_form(
        request, values, [], "Edit plan", f"/planning/{plan_id}/edit",
        invited_names=invited_names, access_ids=db.plan_access_ids(plan_id),
    )


@app.post("/planning/{plan_id}/edit")
async def update_plan_route(request: Request, plan_id: int):
    plan = _require_plan_edit(request, plan_id)
    form = await request.form()
    fields, invited_ids, access_ids, errors = _parse_plan_form(form)
    if errors:
        values = {k: form.get(k) for k in form.keys()}
        names = form.getlist("invited_name")
        return _render_plan_form(
            request, values, errors, "Edit plan", f"/planning/{plan_id}/edit", 422,
            names, access_ids,
        )
    db.save_plan(plan["owner_id"], invited_ids=invited_ids, plan_id=plan_id, **fields)
    db.set_plan_access(plan_id, access_ids)
    return RedirectResponse(f"/planning/{plan_id}", status_code=303)


@app.post("/planning/{plan_id}/players/{player_id}/confirm")
async def set_confirmed_route(request: Request, plan_id: int, player_id: int):
    _require_plan_view(request, plan_id)
    viewer = request.state.player
    if viewer["id"] != player_id and not viewer["is_admin"]:
        raise HTTPException(status_code=403, detail="You can only confirm for yourself")
    if not db.is_invited(plan_id, player_id):
        raise HTTPException(status_code=404, detail="Not invited to this plan")
    form = await request.form()
    db.set_confirmed(plan_id, player_id, form.get("confirmed") == "1")
    return RedirectResponse(f"/planning/{plan_id}", status_code=303)


@app.post("/planning/{plan_id}/clone")
def clone_plan_route(request: Request, plan_id: int):
    _require_plan_edit(request, plan_id)
    new_id = db.clone_plan(plan_id, request.state.player["id"])
    return RedirectResponse(f"/planning/{new_id}/edit", status_code=303)


@app.post("/planning/{plan_id}/delete")
def delete_plan_route(request: Request, plan_id: int):
    _require_plan_edit(request, plan_id)
    db.delete_plan(plan_id)
    return RedirectResponse("/planning", status_code=303)


@app.post("/admin/bgg-token")
async def set_bgg_token(request: Request):
    _require_admin(request)
    form = await request.form()
    token = (form.get("token") or "").strip()
    if token:
        set_setting("bgg_api_token", token)
    return RedirectResponse("/admin?saved=true", status_code=303)
