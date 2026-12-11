# Read-only stats API

Bearer-token JSON API under `/api/v1`. Set `STATS_API_TOKEN` in `.env` (for example `openssl rand -hex 32`) and rebuild; while unset every route answers 503. Send `Authorization: Bearer <token>`. It never exposes email, phone or notes.

| Route | Returns |
| --- | --- |
| `GET /api/v1/games` | `[{key, name}]` |
| `GET /api/v1/players` | every player with `matches`, `wins`, `win_rate` (0-1, null if none) |
| `GET /api/v1/players/{id}` | the same plus a per-game `games` record |
| `GET /api/v1/matches?game=&player_id=&limit=&offset=` | `{total, limit, offset, matches}`, newest first, limit capped at 200 |
| `GET /api/v1/matches/{id}` | one match with per-participant details and any stored Orbit statistics |
