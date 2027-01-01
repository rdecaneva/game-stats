# Stats API

Bearer-token JSON API under `/api/v1`. Set `STATS_API_TOKEN` in `.env` (for example `openssl rand -hex 32`) and rebuild; while unset every route answers 503. Send `Authorization: Bearer <token>`. It never exposes phone or notes, and email only for the invitations to a plan (below).

| Route | Returns |
| --- | --- |
| `GET /api/v1/games` | `[{key, name}]` |
| `GET /api/v1/players?game=` | every player with `favourite_faction` and a `profile` (first/last played, peak month, favourite location, average and longest game, best faction, current streak) (record limited to one game key when given) with `matches`, `wins`, `win_rate` (0-1, null if none) |
| `GET /api/v1/players/{id}` | the same plus a per-game `games` record |
| `GET /api/v1/players/{id}/botc` | that player's Blood on the Clocktower totals over all their games: `{games, wins, storyteller, streak, sides, characters, scripts}`. The last three are lists of `{name, games, wins}`, most played first. Games as Storyteller are only in `storyteller`. `streak` is +N for N wins in a row, -N for losses |
| `GET /api/v1/matches?game=&player_id=&limit=&offset=` | `{total, limit, offset, matches}`, newest first, limit capped at 200 |
| `GET /api/v1/matches/{id}` | one match with per-participant details and any stored Orbit statistics |

## Plans

These routes need a **Read / Write** token (or `BOTC_IMPORT_TOKEN`), also to read: a plan is private to its owner, its Storyteller and the people invited. The calling app says for which player it asks with `player_id`, and must itself know who is signed in. Bodies are JSON. All but the first, `DELETE` and `emails` return the plan: `{id, game, planned_on, planned_at, time_zone, starts_at, notes, script, lobby, owner, storyteller, players}`.

| Route | Does |
| --- | --- |
| `GET /api/v1/plans?player_id=&game=&since=` | `{plans}` that player made, runs or is invited to, soonest first. `since` (a date) leaves out earlier ones |
| `POST /api/v1/plans` | makes one, owned by `player_id`: `planned_on`, `planned_at` (HH:MM), `time_zone` (such as `Europe/Paris`), `notes`, `invited_ids`, `storyteller_id`, `script` (`{name, author, roles}`) |
| `PUT /api/v1/plans/{id}` | changes what is sent and keeps the rest. Only for its owner |
| `DELETE /api/v1/plans/{id}?player_id=` | deletes it for everyone. Only for its owner |
| `GET /api/v1/plans/{id}/emails?player_id=` | `{people: [{id, name, email}]}`: the host, the Storyteller and everyone invited, to send them the invitation. Only for its owner. `email` is empty if they have none. The calling app must not show the addresses |
| `POST /api/v1/plans/{id}/answer` | `answer`: `yes`, `maybe` or `no`, for `player_id`, who must be invited |
| `POST /api/v1/plans/{id}/lobby` | `lobby`: the code of the open game, or empty. Only for the owner and the Storyteller |
| `POST /api/v1/players/find` | `{id, name}` of the one player with this `email`, else 404 |

`starts_at` is the start in UTC, or null without a time and a time zone. In `players`, `answer` is empty until they answer; only `yes` shows as confirmed on the Planning page.

## Getting a token

Admins open **Admin → API tokens**, name a token (any label you like; names need not be unique), choose its permissions (**Read** for this API; **Read / Write** also lets an app send results in through the import routes, such as MTG Tabletop's), and click **Generate token**. The token is shown once; only its hash is stored, and the list afterwards shows its first characters, creation and last-used times. **Revoke** removes it immediately. The `STATS_API_TOKEN` environment value, if set, is accepted as well. With no tokens and no environment value the API answers 503.

## Recording Blood on the Clocktower games

`POST /api/import/botc` (bearer token: a **Read / Write** token or the `BOTC_IMPORT_TOKEN` environment value) records a finished game from the Ravenswood Table server. Body: `gameId`, `playedOn`, `winner` (`good`/`evil`), optional `script` (Trouble Brewing, Bad Moon Rising, Sects & Violets, Custom script), `scriptName`, `scriptAuthor` and `durationSeconds`, an optional `storyteller`, and 5–15 `players` each with `name`, `alignment` and `character` (plus `firstName`/`lastName`/`email` for matching). Players are matched like the MTG import; the Storyteller is stored as non-competing. The same `gameId` updates its match. `?dry_run=1` writes nothing.
