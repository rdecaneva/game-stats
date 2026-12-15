import json
from collections import defaultdict
from dataclasses import dataclass

from .. import bgg


# Kinds that render as a real input and produce a value in match/player details.
INPUT_KINDS = ("text", "number", "textarea", "select", "radio", "checkbox", "date", "url", "email", "table")
# A "section" is a heading-only divider: no name, no value, just breaks up a long form.
LAYOUT_KINDS = ("section",)
FIELD_KINDS = INPUT_KINDS + LAYOUT_KINDS

# Optional built-ins every game can turn on or off: location and length of play on the
# match, score/guest/non-competing per player. Unlike admin-defined fields, these store
# into dedicated match/participant columns rather than the details JSON (see main.py's
# _parse_match_form), so they're tracked separately from custom_match_fields/custom_player_fields
# by name rather than by Field kind.
BUILTIN_FIELDS = {
    "location": {"scope": "match", "label": "Location"},
    "duration": {"scope": "match", "label": "Length (minutes)"},
    "score": {"scope": "player", "label": "Score"},
    "guest": {"scope": "player", "label": "Guest"},
    "nonplayer": {"scope": "player", "label": "Not competing"},
}
RESERVED_FIELD_NAMES = frozenset(BUILTIN_FIELDS)


@dataclass(frozen=True)
class Field:
    """One input on the match or player form, built-in or admin-defined.

    kind: text | number | textarea | select | radio | checkbox | date | url | email | table | section
    options: choices for select/radio, or column labels for table. Unused otherwise.
    """

    name: str
    label: str
    kind: str = "text"
    options: tuple[str, ...] = ()
    required: bool = False


@dataclass
class Table:
    title: str
    headers: list[str]
    rows: list[list]


def group_results(results: list[tuple[str | None, bool]]) -> list[list]:
    """Turn (key, won) pairs into rows of [key, games, wins, win rate].

    Rows with no key are skipped. Sorted by win rate, then games played.
    """
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for key, won in results:
        if not key:
            continue
        counts[key][0] += 1
        counts[key][1] += int(won)

    ordered = sorted(
        counts.items(),
        key=lambda kv: (-kv[1][1] / kv[1][0], -kv[1][0], kv[0].lower()),
    )
    return [
        [key, games, wins, f"{wins / games:.0%}"]
        for key, (games, wins) in ordered
    ]


class Game:
    """Base class for a tracked game. Subclass, set the attributes, and register it in games/__init__.py."""

    key: str = ""
    name: str = ""
    # BoardGameGeek thing id, used for the thumbnail, release year and designer.
    bgg_id: int | None = None
    # Static file (under /static) shown as the game's picture when it has no BGG thumbnail.
    icon: str | None = None
    max_players: int = 4
    match_fields: tuple[Field, ...] = ()
    # Fields recorded once per player (e.g. deck, character, faction).
    player_fields: tuple[Field, ...] = ()
    # Admin-defined fields, loaded from the db on top of the ones above (see games/__init__.py).
    custom_match_fields: tuple[Field, ...] = ()
    custom_player_fields: tuple[Field, ...] = ()
    # Which of BUILTIN_FIELDS this game currently has turned on (see games/__init__.py).
    enabled_builtins: frozenset[str] = frozenset()
    # Page template for this game's stats page. Games with a custom page set their own.
    template: str = "game.html"
    # True for games added from BGG search, whose details live in the db and can go stale.
    is_bgg_managed: bool = False
    synced_at: str | None = None

    @property
    def all_match_fields(self) -> tuple[Field, ...]:
        return tuple(self.match_fields) + tuple(self.custom_match_fields)

    @property
    def all_player_fields(self) -> tuple[Field, ...]:
        return tuple(self.player_fields) + tuple(self.custom_player_fields)

    def bgg_info(self) -> "bgg.BggInfo | None":
        return bgg.fetch(self.bgg_id) if self.bgg_id else None

    # ---- form handling -------------------------------------------------

    def parse_form(self, form) -> tuple[dict, list[dict], list[str]]:
        """Turn submitted form data into (match_details, participants, errors)."""
        errors: list[str] = []

        details: dict = {}
        for f in self.all_match_fields:
            if f.kind in LAYOUT_KINDS:
                continue
            value = _read(form, f.name, f, errors, prefix="")
            if value is not None:
                details[f.name] = value

        score_field = Field("score", "Score", "number")
        participants: list[dict] = []
        for i in range(self.max_players):
            name = (form.get(f"player_{i}_name") or "").strip()
            if not name:
                continue
            player_details: dict = {}
            for f in self.all_player_fields:
                if f.kind in LAYOUT_KINDS:
                    continue
                value = _read(form, f"player_{i}_{f.name}", f, errors, prefix=f"{name}: ")
                if value is not None:
                    player_details[f.name] = value
            score = _read(form, f"player_{i}_score", score_field, errors, prefix=f"{name}: ")
            is_player = form.get(f"player_{i}_nonplayer") != "1"
            won = form.get(f"player_{i}_winner") == "1"
            if won and not is_player:
                errors.append(f"{name} is not competing, so they can't be the winner.")
            participants.append(
                {
                    "player": name,
                    "label": name,
                    "guest": form.get(f"player_{i}_guest") == "1",
                    "is_player": is_player,
                    "won": won,
                    "score": score,
                    "details": player_details,
                }
            )

        if len(participants) < 2:
            errors.append("Enter at least two players.")
        return details, participants, errors

    # ---- stats ---------------------------------------------------------

    def summary(self, matches: list[dict]) -> list[tuple[str, str]]:
        """Headline numbers shown at the top of the game page."""
        return [("Matches played", str(len(matches)))]

    def stats(self, matches: list[dict]) -> list[Table]:
        """Tables shown on the game page. Override to add game-specific breakdowns."""
        player_rows = group_results(
            [(p["player"], p["won"]) for m in matches for p in m["participants"]]
        )
        return [Table("Players", ["Player", "Games", "Wins", "Win rate"], player_rows)]

    def suggestions(self, matches: list[dict]) -> dict[str, list[str]]:
        """Previously used values, keyed by field name, for autocomplete on the form."""
        text_fields = [f for f in self.all_player_fields if f.kind not in ("checkbox", "table") + LAYOUT_KINDS]
        result: dict[str, set[str]] = {"player": set()}
        for f in text_fields:
            result[f.name] = set()
        for m in matches:
            for p in m["participants"]:
                result["player"].add(p["player"])
                for f in text_fields:
                    value = p["details"].get(f.name)
                    if value:
                        result[f.name].add(str(value))
        return {k: sorted(v, key=str.lower) for k, v in result.items()}


def _read(form, name: str, field: Field, errors: list[str], prefix: str):
    """Read and coerce one form value to the field's type. Returns None when empty."""
    if field.kind == "checkbox":
        checked = form.get(name) == "1"
        if field.required and not checked:
            errors.append(f"{prefix}{field.label} is required.")
        return checked

    if field.kind == "table":
        raw = form.get(name)
        if not raw:
            if field.required:
                errors.append(f"{prefix}{field.label} needs at least one row.")
            return None
        try:
            rows = json.loads(raw)
        except ValueError:
            errors.append(f"{prefix}{field.label} is not valid.")
            return None
        rows = [r for r in rows if any((v or "").strip() for v in r.values())]
        if not rows:
            if field.required:
                errors.append(f"{prefix}{field.label} needs at least one row.")
            return None
        return rows

    raw = form.get(name)
    value = (raw or "").strip() if isinstance(raw, str) else raw
    if value in (None, ""):
        if field.required:
            errors.append(f"{prefix}{field.label} is required.")
        return None
    if field.kind == "number":
        try:
            return int(value)
        except ValueError:
            errors.append(f"{prefix}{field.label} must be a whole number.")
            return None
    if field.kind in ("select", "radio") and value not in field.options:
        errors.append(f"{prefix}{field.label} must be one of the listed options.")
        return None
    return value
