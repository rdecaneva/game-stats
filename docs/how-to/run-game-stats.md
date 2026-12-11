# How to run Game Stats

## With Docker

```bash
docker compose up -d --build
```

Then open http://localhost:8080 (or http://<your-host>:8080 from a phone on the same network). To use a different host port, set `PORT=9000 docker compose up -d`.

Data is stored in `./data/stats.db` on the host, so it survives rebuilds.

The container runs as uid 1000. If your user id differs, build with yours so it can write to `./data`:

```bash
docker compose build --build-arg UID=$(id -u)
docker compose up -d
```

## Locally (without Docker)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/uvicorn app.main:app --reload
```

## Run the tests

```bash
.venv/bin/pytest
```

## Version

The version lives in `app/VERSION` (plain `MAJOR.MINOR.PATCH`) and shows in the bottom-right corner of every page. After a completed change, run `python3 scripts/bump-version.py` to raise the patch number; edit the file by hand for minor or major releases.
