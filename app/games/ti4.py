from ..stats import format_duration
from .base import Field, Game, Table, group_results

EDITIONS = (
    "Base game",
    "Prophecy of Kings",
    "Other",
)


def most_wins(leaders, best):
    """One leader reads "Name (3)"; a tie reads "3 wins" with every tied name listed under it."""
    if not leaders:
        return "—"
    if len(leaders) == 1:
        return f"{leaders[0]} ({best})"
    return (f"{best} {"win" if best == 1 else "wins"} · tied", leaders)


class TwilightImperium4(Game):
    key = "ti4"
    name = "Twilight Imperium (4th Edition)"
    bgg_id = 233078
    max_players = 8
    template = "games/ti4.html"
    # Edition/Notes/Faction used to be hardcoded here. They're seeded into the database
    # as ordinary per-game fields on first startup (see games/__init__.py:seed_default_fields)
    # so admins can edit or remove them from the match form, same as any other field.

    def summary(self, matches):
        players = {p["player"] for m in matches for p in m["participants"]}
        factions = {p["details"].get("faction") for m in matches for p in m["participants"]} - {None, ""}
        winners = [p["player"] for m in matches for p in m["participants"] if p["won"]]
        best = max((winners.count(w) for w in set(winners)), default=0)
        leaders = sorted((w for w in set(winners) if winners.count(w) == best), key=str.lower)
        return [
            ("Games played", str(len(matches))),
            ("Players", str(len(players))),
            ("Factions used", str(len(factions))),
            ("Most wins", most_wins(leaders, best)),
        ]

    def stats(self, matches):
        seats = [(m, p) for m in matches for p in m["participants"]]
        player_results = [(p["player"], p["won"]) for _, p in seats]
        faction_results = [(p["details"].get("faction"), p["won"]) for _, p in seats]
        edition_results = [(m["details"].get("edition"), p["won"]) for m, p in seats]
        total = len(matches) or 1

        # Faction table: also how often each faction is picked, as a share of games played.
        factions = [
            [name, games, f"{games / total:.0%}", wins, rate]
            for name, games, wins, rate in group_results(faction_results)
        ]
        factions.sort(key=lambda r: (-r[1], -r[3], r[0].lower()))

        # Wins by year, newest first.
        by_year: dict[str, list[int]] = {}
        for m in matches:
            year = (m["played_on"] or "")[:4]
            if year:
                by_year.setdefault(year, [0, 0])[0] += 1
        for m, p in seats:
            year = (m["played_on"] or "")[:4]
            if year and p["won"]:
                by_year[year][1] += 1
        years = [[y, g, w] for y, (g, w) in sorted(by_year.items(), reverse=True)]

        # Who has won with which faction.
        wins = [[p["player"], p["details"].get("faction") or "—", m["played_on"]]
                for m, p in sorted(seats, key=lambda s: s[0]["played_on"] or "", reverse=True) if p["won"]]

        tables = [
            Table("Players", ["Player", "Games", "Wins", "Win rate"], group_results(player_results)),
            Table("Factions", ["Faction", "Games", "% of games", "Wins", "Win rate"], factions),
            Table("Winners", ["Player", "Faction", "Date"], wins),
            Table("By year", ["Year", "Games", "Wins recorded"], years),
        ]
        tables += self._orbit_tables(matches)
        if any(key for key, _ in edition_results):
            tables.append(Table("By edition", ["Edition", "Games", "Wins", "Win rate"], group_results(edition_results)))
        return tables

    # ---- statistics sent from Orbit -------------------------------------------------------

    def _orbit_tables(self, matches):
        """Strategy cards, turns and VP sources, only over games that came from Orbit (the
        spreadsheet games have none, and would skew the averages)."""
        games = [m for m in matches if m.get("orbit")]
        if not games:
            return []
        per_player: dict[str, dict] = {}
        cards: dict[str, list[int]] = {}
        sources: dict[str, int] = {}
        for m in games:
            names = m["orbit"].get("cards") or []
            winners = {p["player"] for p in m["participants"] if p["won"]}
            for player, st in (m["orbit"].get("players") or {}).items():
                row = per_player.setdefault(player, {
                    "games": 0, "turns": 0, "passes": 0, "speaker": 0, "gained": 0, "lost": 0,
                    "techs": 0, "turn_ms": 0, "total_ms": 0, "picks": {}})
                row["games"] += 1
                for key, label in (("turns", "turns"), ("passes", "passes"), ("speaker", "roundsAsSpeaker"),
                                   ("gained", "vpGained"), ("lost", "vpLost"), ("techs", "technologiesGained")):
                    row[key] += st.get(label) or 0
                turn_ms = (st.get("averageTurnMs") or 0) * (st.get("turns") or 0)
                row["turn_ms"] += turn_ms
                row["total_ms"] += st.get("totalTimeMs") or turn_ms
                for card, n in (st.get("pickCounts") or {}).items():
                    name = names[int(card) - 1] if card.isdigit() and 0 < int(card) <= len(names) else f"Card {card}"
                    row["picks"][name] = row["picks"].get(name, 0) + n
                    by_card = cards.setdefault(name, [0, 0])
                    by_card[0] += n
                    if player in winners:
                        by_card[1] += n
                for src in st.get("vpBySource") or []:
                    sources[src.get("label") or src.get("source") or "Other"] = (
                        sources.get(src.get("label") or src.get("source") or "Other", 0) + (src.get("points") or 0))

        def avg_turn(row):
            if not row["turns"]:
                return "—"
            seconds = round(row["turn_ms"] / row["turns"] / 1000)
            return f"{seconds // 60}m {seconds % 60:02d}s"

        def total_time(row):
            return format_duration(row["total_ms"] / 1000) if row["total_ms"] else "—"

        card_rows = sorted(([c, n, w, f"{w / n:.0%}"] for c, (n, w) in cards.items()), key=lambda r: (-r[1], r[0]))
        player_rows = sorted((
            [name, r["games"], r["turns"], r["passes"], avg_turn(r), total_time(r), r["speaker"], r["gained"], r["lost"], r["techs"],
             max(r["picks"], key=lambda c: (r["picks"][c], c)) + f" ({max(r['picks'].values())})" if r["picks"] else "—"]
            for name, r in per_player.items()), key=lambda r: (-r[1], r[0].lower()))
        source_rows = sorted(([label, pts] for label, pts in sources.items() if pts), key=lambda r: -r[1])
        suffix = f" · {len(games)} Orbit game{'s' if len(games) != 1 else ''}"
        return [
            Table("Strategy cards" + suffix, ["Card", "Picks", "Picked by winners", "Winner share"], card_rows),
            Table("Orbit player stats" + suffix, ["Player", "Games", "Turns", "Passes", "Avg turn", "Total time",
                                                  "Speaker rounds", "VP gained", "VP lost", "Techs", "Favourite card"], player_rows),
            Table("Victory points by source" + suffix, ["Source", "VP"], source_rows),
        ]
