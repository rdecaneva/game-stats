from .. import db
from .base import BUILTIN_FIELDS, Field, Game, RESERVED_FIELD_NAMES
from .botc import BloodOnTheClocktower
from .generic import GenericGame
from .mtg import FORMATS, MagicTheGathering
from .ti4 import EDITIONS, TwilightImperium4

# Games defined in code. The key is used in URLs and stored with each match.
# Games added from BoardGameGeek search live in the database and are merged in by all_games().
CODE_GAMES: dict[str, Game] = {g.key: g for g in (MagicTheGathering(), TwilightImperium4(), BloodOnTheClocktower())}

# What MTG and TI4's match/player fields used to be hardcoded as, before they became
# ordinary per-game fields. Used only to seed the database once (see seed_default_fields).
_CODE_GAME_FIELDS: dict[str, dict[str, tuple[Field, ...]]] = {
    "mtg": {
        "match": (
            Field("format", "Format", "select", FORMATS, required=True),
            Field("turns", "Turns", "number"),
            Field("notes", "Notes", "textarea"),
        ),
        "player": (Field("deck", "Deck"),),
    },
    "ti4": {
        "match": (
            Field("edition", "Edition", "select", EDITIONS, required=True),
            Field("notes", "Notes", "textarea"),
        ),
        "player": (Field("faction", "Faction"),),
    },
}


def _attach_custom_fields(game: Game) -> Game:
    """Layer admin-defined template fields (see /games/{key}/template) onto a game instance."""
    rows = db.list_game_fields(game.key)
    custom = [r for r in rows if r["name"] not in RESERVED_FIELD_NAMES]
    game.custom_match_fields = tuple(
        Field(r["name"], r["label"], r["kind"], tuple(r["options"]), r["required"])
        for r in custom if r["scope"] == "match"
    )
    game.custom_player_fields = tuple(
        Field(r["name"], r["label"], r["kind"], tuple(r["options"]), r["required"])
        for r in custom if r["scope"] == "player"
    )
    game.enabled_builtins = frozenset(
        r["name"] for r in rows if r["name"] in RESERVED_FIELD_NAMES
    )
    return game


def seed_default_fields() -> None:
    _seed_initial()
    _seed_added_games()
    _seed_botc_script_fields()


def _seed_added_games() -> None:
    """Code games added after the one-time seed above get their own once-only seed."""
    game = CODE_GAMES["botc"]
    if db.get_setting("seeded_fields_botc"):
        return
    for scope, fields in (("match", game.match_fields), ("player", game.player_fields)):
        for f in fields:
            db.save_game_field(game.key, scope, f.name, f.label, f.kind, list(f.options), f.required)
    for name, spec in BUILTIN_FIELDS.items():
        db.save_game_field(game.key, spec["scope"], name, spec["label"], "builtin", [], False)
    db.set_setting("seeded_fields_botc", "1")


def _seed_botc_script_fields() -> None:
    """Script name/author came after the first botc seed; add just those two once, leaving admin edits alone."""
    if db.get_setting("seeded_fields_botc_script"):
        return
    game = CODE_GAMES["botc"]
    for f in game.match_fields:
        if f.name in ("script_name", "script_author"):
            db.save_game_field(game.key, "match", f.name, f.label, f.kind, list(f.options), f.required)
    db.set_setting("seeded_fields_botc_script", "1")


def _seed_initial() -> None:
    """One-time migration: move each code game's hardcoded match/player fields into the
    database (so admins can edit or remove them like any other field) and turn on the
    built-ins (location, length, score, guest, non-competing) for every game that already
    exists, preserving today's form. Games added after this has run start with just the
    fixed fields (date, time, player name and winner) until an admin opts into more."""
    if db.get_setting("seeded_default_fields"):
        return
    for key, scopes in _CODE_GAME_FIELDS.items():
        for scope, fields in scopes.items():
            for f in fields:
                db.save_game_field(key, scope, f.name, f.label, f.kind, list(f.options), f.required)
    keys = list(CODE_GAMES) + [row["key"] for row in db.load_added_games()]
    for key in keys:
        for name, spec in BUILTIN_FIELDS.items():
            db.save_game_field(key, spec["scope"], name, spec["label"], "builtin", [], False)
    db.set_setting("seeded_default_fields", "1")


def all_games() -> dict[str, Game]:
    games: dict[str, Game] = {
        key: g for key, g in CODE_GAMES.items()
    }
    for row in db.load_added_games():
        games.setdefault(row["key"], GenericGame(row))
    for g in games.values():
        _attach_custom_fields(g)
    return dict(sorted(games.items(), key=lambda kv: kv[1].name.lower()))


def get_game(key: str) -> Game | None:
    if key in CODE_GAMES:
        return _attach_custom_fields(CODE_GAMES[key])
    for row in db.load_added_games():
        if row["key"] == key:
            return _attach_custom_fields(GenericGame(row))
    return None
