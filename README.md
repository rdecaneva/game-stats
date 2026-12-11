# Game Stats

A small, mobile-friendly web app for tracking results of board and card games. Each game is a
small Python class, so new games can be added without touching the rest of the app.

Currently supported: **Magic: The Gathering** (1v1 and multiplayer, with decks, formats, and turn counts).

## Stack

- FastAPI + Jinja2 server-rendered pages (no JavaScript build step)
- SQLite (a single file in `data/`)
- Plain CSS, mobile-first, with light and dark themes
- Docker / docker compose

## Quick start

```bash
docker compose up -d --build
```

Then open http://localhost:8080. Data is stored in `./data/stats.db`.

## Documentation

See [docs/README.md](docs/README.md):

- [How to run Game Stats](docs/how-to/run-game-stats.md) (Docker, local, tests)
- [How to add a new game](docs/how-to/add-a-game.md)
- [How to sign in with decanID](docs/how-to/sign-in-with-decanid.md)
- [How to deploy behind the shared Decan Cloud ingress](docs/how-to/deploy-behind-shared-ingress.md)
- [Project layout and stack](docs/reference/project-layout.md)

## Roadmap

- Edit existing matches
- Per-player filters and head-to-head records
- iOS app that talks to the same JSON API (a `/api` layer is the next step)
