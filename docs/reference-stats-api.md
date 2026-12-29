# Read-only stats API

Bearer-token JSON API under `/api/v1`. Set `STATS_API_TOKEN` in `.env` (for example `openssl rand -hex 32`) and rebuild; while unset every route answers 503. Send `Authorization: Bearer <token>`. It never exposes email, phone or notes.

| Route | Returns |
| --- | --- |
| `GET /api/v1/games` | `[{key, name}]` |
| `GET /api/v1/players?game=` | every player with `favourite_faction` and a `profile` (first/last played, peak month, favourite location, average and longest game, best faction, current streak) (record limited to one game key when given) with `matches`, `wins`, `win_rate` (0-1, null if none) |
| `GET /api/v1/players/{id}` | the same plus a per-game `games` record |
| `GET /api/v1/players/{id}/botc` | that player's Blood on the Clocktower totals over all their games: `{games, wins, storyteller, streak, sides, characters, scripts}`. The last three are lists of `{name, games, wins}`, most played first. Games as Storyteller are only in `storyteller`. `streak` is +N for N wins in a row, -N for losses |
| `GET /api/v1/matches?game=&player_id=&limit=&offset=` | `{total, limit, offset, matches}`, newest first, limit capped at 200 |
| `GET /api/v1/matches/{id}` | one match with per-participant details and any stored Orbit statistics |

## Getting a token

Admins open **Admin → API tokens**, name a token (any label you like; names need not be unique), choose its permissions (**Read** for this API; **Read / Write** also lets an app send results in through the import routes, such as MTG Tabletop's), and click **Generate token**. The token is shown once; only its hash is stored, and the list afterwards shows its first characters, creation and last-used times. **Revoke** removes it immediately. The `STATS_API_TOKEN` environment value, if set, is accepted as well. With no tokens and no environment value the API answers 503.

## Recording Blood on the Clocktower games

`POST /api/import/botc` (bearer token: a **Read / Write** token or the `BOTC_IMPORT_TOKEN` environment value) records a finished game from the Ravenswood Table server. Body: `gameId`, `playedOn`, `winner` (`good`/`evil`), optional `script` (Trouble Brewing, Bad Moon Rising, Sects & Violets, Custom script), `scriptName`, `scriptAuthor` and `durationSeconds`, an optional `storyteller`, and 5–15 `players` each with `name`, `alignment` and `character` (plus `firstName`/`lastName`/`email` for matching). Players are matched like the MTG import; the Storyteller is stored as non-competing. The same `gameId` updates its match. `?dry_run=1` writes nothing.
