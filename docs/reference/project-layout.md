# Project layout and stack

## Stack

- FastAPI + Jinja2 server-rendered pages (no JavaScript build step)
- SQLite (a single file in `data/`)
- Plain CSS, mobile-first, with light and dark themes
- Docker / docker compose

## Layout

```
app/
  main.py            FastAPI routes
  db.py              SQLite schema and queries
  games/
    base.py          Game base class: form fields, parsing, stats
    mtg.py           Magic: The Gathering definition
    __init__.py      Registry of games
  templates/         Jinja2 pages (mobile-first)
  static/style.css   Styles
tests/
```
