from .base import Field, Game, Table, group_results

FORMATS = (
    "Commander",
    "Standard",
    "Pioneer",
    "Modern",
    "Legacy",
    "Pauper",
    "Limited",
    "Other",
)


class MagicTheGathering(Game):
    key = "mtg"
    name = "Magic: The Gathering"
    max_players = 6
    bgg_id = 463
    icon = "mtg.svg"
    # Format/Turns/Notes/Deck used to be hardcoded here. They're seeded into the database
    # as ordinary per-game fields on first startup (see games/__init__.py:seed_default_fields)
    # so admins can edit or remove them from the match form, same as any other field.

    def summary(self, matches):
        turns = [m["details"]["turns"] for m in matches if "turns" in m["details"]]
        avg_turns = f"{sum(turns) / len(turns):.1f}" if turns else "—"
        return [
            ("Matches played", str(len(matches))),
            ("Average turns", avg_turns),
        ]

    def stats(self, matches):
        player_results = [(p["player"], p["won"]) for m in matches for p in m["participants"]]
        deck_results = [
            (p["details"].get("deck"), p["won"]) for m in matches for p in m["participants"]
        ]
        format_results = [
            (m["details"].get("format"), p["won"]) for m in matches for p in m["participants"]
        ]
        headers = ["Games", "Wins", "Win rate"]
        return [
            Table("Players", ["Player", *headers], group_results(player_results)),
            Table("Decks", ["Deck", *headers], group_results(deck_results)),
            Table("By format", ["Format", *headers], group_results(format_results)),
        ]
