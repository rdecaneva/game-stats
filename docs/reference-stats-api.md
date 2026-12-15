# Read-only stats API

Bearer-token JSON API under `/api/v1`. Set `STATS_API_TOKEN` in `.env` (for example `openssl rand -hex 32`) and rebuild; while unset every route answers 503. Send `Authorization: Bearer <token>`. It never exposes email, phone or notes.

| Route | Returns |
| --- | --- |
| `GET /api/v1/games` | `[{key, name}]` |
| `GET /api/v1/players?game=` | every player with `favourite_faction` and a `profile` (first/last played, peak month, favourite location, average and longest game, best faction, current streak) (record limited to one game key when given) with `matches`, `wins`, `win_rate` (0-1, null if none) |
| `GET /api/v1/players/{id}` | the same plus a per-game `games` record |
| `GET /api/v1/matches?game=&player_id=&limit=&offset=` | `{total, limit, offset, matches}`, newest first, limit capped at 200 |
| `GET /api/v1/matches/{id}` | one match with per-participant details and any stored Orbit statistics |

## Getting a token

Admins open **Admin → API tokens**, name a token (any label you like; names need not be unique), choose what it is used for (**Reading stats** for this API, or **Sending games from MTG Tabletop** for the tabletop's import), and click **Generate token**. A token only works for the purpose it was made for. The token is shown once; only its hash is stored, and the list afterwards shows its first characters, creation and last-used times. **Revoke** removes it immediately. The `STATS_API_TOKEN` environment value, if set, is accepted as well. With no tokens and no environment value the API answers 503.
