"""Import Twilight Imperium 4 results from the "Twilight Stats" spreadsheet.

Usage: python scripts/import_ti4_stats.py PATH_TO.xlsx [--dry-run]
Set DB_PATH to import into a database other than the default.

Reads the "Game Tracker" sheet (one row per player per game: date, player, faction, winner mark)
and the "Games" sheet (notes and game duration per date). Players that match exactly one existing
player record are linked to it; new names get a player record (no email yet) so they can be
linked to decanID later. A name shared by several records is kept as a plain label. Games with no player rows (the early ones only have a date) are skipped. Re-running
is safe: a date that already has a Twilight Imperium match is left alone.
"""
import sys
from collections import OrderedDict
from datetime import datetime, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpyxl  # noqa: E402

from app import db  # noqa: E402


def main(path: str, dry_run: bool) -> None:
    wb = openpyxl.load_workbook(path, data_only=True)
    games: "OrderedDict[str, list[tuple]]" = OrderedDict()
    for date, player, faction, winner, *_ in wb["Game Tracker"].iter_rows(min_row=2, values_only=True):
        if isinstance(date, datetime) and player:
            games.setdefault(date.date().isoformat(), []).append((player.strip(), (faction or "").strip(), bool(winner)))

    extras = {}
    for date, _winner, notes, length, *_ in wb["Games"].iter_rows(min_row=2, values_only=True):
        if isinstance(date, datetime):
            seconds = (length.hour * 3600 + length.minute * 60 + length.second) if isinstance(length, time) else None
            extras[date.date().isoformat()] = (notes or "", seconds)

    db.init_db()
    existing = {m["played_on"] for m in db.load_matches("ti4")}
    imported = skipped = 0
    for played_on, rows in games.items():
        if played_on in existing:
            skipped += 1
            continue
        notes, seconds = extras.get(played_on, ("", None))
        participants = []
        for name, faction, won in rows:
            ids = db.find_player_ids_by_label(name)
            participants.append({
                "player_id": ids[0] if len(ids) == 1 else (db.create_unlinked_player(name) if not ids else None),
                "label": name, "is_player": True, "won": won, "score": None,
                "details": {"faction": faction} if faction else {},
            })
        details = {"notes": notes} if notes else {}
        print(f"{played_on}: {len(rows)} players, {sum(w for *_, w in rows)} winner(s)"
              + (f", {seconds // 60} min" if seconds else ""))
        if not dry_run:
            db.insert_match("ti4", played_on, details, participants, duration_seconds=seconds)
        imported += 1
    no_data = [d for d in extras if d not in games]
    print(f"{'Would import' if dry_run else 'Imported'} {imported}, already present {skipped}; "
          f"{len(no_data)} dated games have no player rows and were skipped.")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 1:
        raise SystemExit(__doc__)
    main(args[0], "--dry-run" in sys.argv)
