# How to add a new game

1. Create `app/games/<name>.py` with a subclass of `Game`:
   - `key` (used in URLs, e.g. `"chess"`) and `name` (display name)
   - `max_players` (number of player rows on the form)
   - `match_fields`: per-match inputs (`Field(name, label, kind, options, required)`)
   - `player_fields`: per-player inputs (e.g. faction, character)
   - Optionally override `summary()` and `stats()` to add game-specific numbers and tables.
2. Register it in `app/games/__init__.py`.

Results are stored generically (a match row, participant rows, and JSON details), so no
database migration is needed for a new game.

See also the [project layout](../reference/project-layout.md).
