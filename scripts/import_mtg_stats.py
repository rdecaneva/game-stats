"""Import the Tuesday Magic: The Gathering (Commander) results.

Usage: python scripts/import_mtg_stats.py [--dry-run]
Set DB_PATH to import into a database other than the default.

Each game is one comma-separated entry `Deck(Pilot)` in RESULTS: the winning deck. A `/` inside an
entry means two winners in the same game. Everyone who attended that night is recorded as a
participant (the leading marks give who was missing); only winners have a deck. Re-running is safe:
a date that already has a Magic match is left alone.
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402

YEAR = 2026
# * = missing Alex, ^ = missing Ben, " = missing Ryan M, ~ = missing Ryan D
MISSING = {"*": "Alex", "^": "Ben", "“": "Ryan M", "”": "Ryan M", '"': "Ryan M", "~": "Ryan D"}
PLAYERS = {  # short name -> (first, last) of the existing player record
    "Ryan M": ("Ryan", "McWilliams"), "Ryan D": ("Ryan", "de'Caneva"),
    "Ben": ("Benjamin", "Jaffe"), "Alex": ("Alex", "Guttman"),
}
RESULTS = """\
5/12: Turtles(Ryan M)
5/19: Eggman(Alex)
5/26: Sauron(Ben)
6/2: Krenko(Ben), Auntie(Alex)
6/9: Bello(Ryan D), Killian(Ryan D), Krenko(Ben)
6/16: Animar(Ryan M), Eriette(Alex)
6/23: Jane Foster(Alex), Animar(Ryan M), Thassa(Ryan M)
*6/27: Killian(Ryan D)
*6/30: T’Challa(Ryan M), T’Challa(Ryan M), Dr. Doom(Ben)
*7/7: T’Challa(Ryan M), Captain America(Ryan M), Mister Fantastic(Ryan D)
^7/14: Captain America(Ryan D)
^7/21: Invisible Woman(Alex), Thassa(Ryan M)
7/28: Invisible Woman(Alex), Animar(Ryan M)
8/4: Mogis(Ryan M), Killian(Ryan D)
^8/11: Ms. Bumbleflower(Ryan D), Captain America(Ryan D), Auntie(Alex)
8/18: Captain America(Ben), Bello(Ryan D)
“*8/25: Turtles(Ben), Ms. BumbleflowerV2(Ryan D), Bruce Banner(Ben), Bruce Banner(Ben), Dr. Doom(Ben), Captain America(Ryan D)
*9/2: Bruce Banner(Ben), Lucky(Ryan M), Dr. Doom(Ben)
*9/8: Thassa(Ryan M), Animar(Ryan M), Mogis(Ryan M), Mogis(Ryan M)
9/15: Edgar(Ryan D)
9/22: Mari(Ryan M)/Mathas(Alex), Tom Bombadil(Ben)
9/29: Eriette(Alex)/Ms. BumbleflowerV2(Ryan D), Spider-Punk(Ryan M), Turtles(Alex)
10/6: Tom Bombadil(Ben)/Eggman(Alex), Animar(Ryan M), T’Challa(Alex)
10/13: Thanos(Alex), Arahbo(Ryan M)
*10/20: Rasaad(Ryan D), Mari(Ryan M), Bello(Ryan D)
*10/27: Ultima(Ben), T’Challa(Ryan M), Rasaad(Ryan D)
11/3: Rasaad(Ryan D)
11/10: Worf(Ryan M)
“11/17:
~11/24: Spider-Punk(Ryan M), Arahbo(Ryan M), Mogis(Ryan M), Borg Queen(Ben)
"""
RYAN_M_RECORD = (
    "Ryan M deck record (W-L-D): Thassa 3-6-4, Turtles 1-5-1, Animar 5-2, T'Challa 4-4, Lucky 1-8, "
    "Mogis 4-6-2, Cap 1 (borrowed), Mari 2-1, Spider-Punk 2-1, Arahbo 2-1-1, Worf 1 (borrowed). "
    "Draw = a game Ryan M didn't finish. Overall 26 wins, 35 losses."
)


def player_ids() -> dict[str, int]:
    ids = {}
    with db.connect() as conn:
        for short, (first, last) in PLAYERS.items():
            rows = conn.execute(
                "SELECT id FROM players WHERE first_key = ? AND last_key = ?",
                (db.norm(first), db.norm(last)),
            ).fetchall()
            if len(rows) != 1:
                raise SystemExit(f"Expected exactly one player named {first} {last}, found {len(rows)}.")
            ids[short] = rows[0]["id"]
    return ids


def main(dry_run: bool) -> None:
    db.init_db()
    ids = player_ids()
    existing = {m["played_on"] for m in db.load_matches("mtg")}
    imported = skipped = games_total = 0
    first = True
    for line in RESULTS.splitlines():
        m = re.match(r"^([*^“”\"~]*)(\d+)/(\d+):\s*(.*)$", line.strip())
        marks, month, day, rest = m.groups()
        played_on = f"{YEAR}-{int(month):02d}-{int(day):02d}"
        games = [g.strip() for g in rest.split(",") if g.strip()]
        if not games:
            continue
        if played_on in existing:
            skipped += 1
            continue
        absent = {MISSING[c] for c in marks}
        attendees = [p for p in PLAYERS if p not in absent]
        for g in games:
            winners = {}  # pilot -> deck
            for deck, pilot in re.findall(r"([^()/]+?)\(([^)]+)\)", g):
                winners[pilot.strip()] = deck.strip()
            unknown = (set(winners) | set(attendees)) - set(PLAYERS)
            if unknown or not set(winners) <= set(attendees):
                raise SystemExit(f"{played_on}: winner not among attendees or unknown name in {g!r}")
            participants = [
                {"player_id": ids[p], "label": p, "is_player": True, "won": p in winners, "score": None,
                 "details": {"deck": winners[p]} if p in winners else {}}
                for p in attendees
            ]
            details = {"format": "Commander"}
            if first:
                details["notes"] = RYAN_M_RECORD
                first = False
            print(f"{played_on}: {len(attendees)} players, won: " + ", ".join(f"{d} ({p})" for p, d in winners.items()))
            if not dry_run:
                db.insert_match("mtg", played_on, details, participants)
            games_total += 1
        imported += 1
    print(f"{'Would import' if dry_run else 'Imported'} {games_total} games on {imported} nights; "
          f"{skipped} nights already present.")


if __name__ == "__main__":
    main("--dry-run" in sys.argv)
