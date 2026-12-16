from .base import Field, Game, Table, group_results

SCRIPTS = ("Trouble Brewing", "Bad Moon Rising", "Sects & Violets", "Custom script", "Other")
SIDES = ("Good", "Evil")


class BloodOnTheClocktower(Game):
    key = "botc"
    name = "Blood on the Clocktower"
    max_players = 16  # up to 15 players plus the Storyteller (recorded as a non-competing participant)
    match_fields = (
        Field("script", "Script", "select", SCRIPTS),
        Field("script_name", "Script name"),
        Field("script_author", "Script author"),
        Field("winner", "Winning side", "select", SIDES),
        Field("notes", "Notes", "textarea"),
    )
    player_fields = (
        Field("character", "Character"),
        Field("alignment", "Side", "select", SIDES),
    )

    def summary(self, matches):
        sides = [m["details"].get("winner") for m in matches]
        return [
            ("Games played", str(len(matches))),
            ("Good wins", str(sides.count("Good"))),
            ("Evil wins", str(sides.count("Evil"))),
        ]

    def stats(self, matches):
        competing = [(m, p) for m in matches for p in m["participants"] if p["is_player"]]
        headers = ["Games", "Wins", "Win rate"]
        return [
            Table("Players", ["Player", *headers], group_results([(p["player"], p["won"]) for _, p in competing])),
            Table("Characters", ["Character", *headers], group_results([(p["details"].get("character"), p["won"]) for _, p in competing])),
            Table("By side", ["Side", *headers], group_results([(p["details"].get("alignment"), p["won"]) for _, p in competing])),
            Table("By script", ["Script", *headers], group_results([(m["details"].get("script_name") or m["details"].get("script"), p["won"]) for m, p in competing])),
        ]
