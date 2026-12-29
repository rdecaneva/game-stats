import hashlib
import json
import secrets
import time
import uuid
import os
import sqlite3
import unicodedata
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    first_name    TEXT NOT NULL,
    last_name     TEXT NOT NULL,
    nickname      TEXT NOT NULL DEFAULT '',
    email         TEXT NOT NULL,
    phone         TEXT NOT NULL DEFAULT '',
    notes         TEXT NOT NULL DEFAULT '',
    first_key     TEXT NOT NULL,
    last_key      TEXT NOT NULL,
    nick_key      TEXT NOT NULL DEFAULT '',
    email_key     TEXT NOT NULL UNIQUE,
    show_email    INTEGER NOT NULL DEFAULT 0,
    show_phone    INTEGER NOT NULL DEFAULT 0,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    password_hash TEXT,
    confirm_token TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_players_name ON players(first_key, last_key);

CREATE TABLE IF NOT EXISTS locations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    name_key    TEXT NOT NULL UNIQUE,
    type        TEXT NOT NULL DEFAULT '',
    street      TEXT NOT NULL DEFAULT '',
    city        TEXT NOT NULL DEFAULT '',
    region      TEXT NOT NULL DEFAULT '',
    postal_code TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS matches (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    game             TEXT NOT NULL,
    played_on        TEXT NOT NULL,
    played_at        TEXT,
    details          TEXT NOT NULL DEFAULT '{}',
    location_id      INTEGER REFERENCES locations(id),
    duration_seconds INTEGER,
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Full Orbit statistics for a match that was sent from an Orbit game. Kept apart from
-- matches.details so editing the match in the form never wipes them.
CREATE TABLE IF NOT EXISTS orbit_matches (
    match_id      INTEGER PRIMARY KEY REFERENCES matches(id) ON DELETE CASCADE,
    orbit_game_id TEXT NOT NULL UNIQUE,
    data          TEXT NOT NULL,
    imported_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Which stats match came from which finished MTG Tabletop game, so sending a game again
-- (a corrected winner, a retry) updates the match instead of adding a second one.
CREATE TABLE IF NOT EXISTS tabletop_matches (
    match_id     INTEGER PRIMARY KEY REFERENCES matches(id) ON DELETE CASCADE,
    tabletop_id  TEXT NOT NULL UNIQUE,
    imported_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS participants (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id  INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    player_id INTEGER REFERENCES players(id),   -- NULL for an anonymous guest
    label     TEXT NOT NULL DEFAULT '',         -- the guest's name, when player_id is NULL
    is_player INTEGER NOT NULL DEFAULT 1,       -- 0 for automas, bots, explainers, etc.
    won       INTEGER NOT NULL DEFAULT 0,
    score     INTEGER,
    rank      INTEGER,
    details   TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS games (
    key        TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    bgg_id     INTEGER,
    year       TEXT,
    designers  TEXT NOT NULL DEFAULT '[]',
    thumbnail  TEXT,
    synced_at  TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS api_tokens (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT NOT NULL,
    token_hash   TEXT NOT NULL UNIQUE,
    prefix       TEXT NOT NULL,
    created_by   INTEGER,
    created_at   TEXT NOT NULL,
    last_used_at TEXT,
    scope        TEXT NOT NULL DEFAULT 'read'
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS game_fields (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    game_key TEXT NOT NULL,
    scope    TEXT NOT NULL,              -- 'match' or 'player'
    name     TEXT NOT NULL,              -- form field name, unique within (game_key, scope)
    label    TEXT NOT NULL,
    kind     TEXT NOT NULL,              -- text|number|textarea|select|radio|checkbox|date|url|email|section|table
    options  TEXT NOT NULL DEFAULT '[]', -- JSON list: select/radio choices, or table column labels
    required INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS plans (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id   INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    game       TEXT NOT NULL,
    planned_on TEXT NOT NULL DEFAULT '',
    planned_at TEXT,
    notes      TEXT NOT NULL DEFAULT '',
    chores     TEXT NOT NULL DEFAULT '[]',
    food       TEXT NOT NULL DEFAULT '[]',
    time_zone  TEXT NOT NULL DEFAULT '',
    storyteller_id INTEGER REFERENCES players(id) ON DELETE SET NULL,
    script     TEXT NOT NULL DEFAULT '',
    lobby      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- A plan's roster: who's invited and who has confirmed. A row's absence means
-- "not invited" — dropping a row (e.g. when unchecking invited on save) also
-- drops any confirmation, same as never having been asked.
-- answer: '', 'yes', 'maybe' or 'no'. confirmed goes with it (yes), and is all that rows from before answers have.
CREATE TABLE IF NOT EXISTS plan_players (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id   INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    invited   INTEGER NOT NULL DEFAULT 1,
    confirmed INTEGER NOT NULL DEFAULT 0,
    answer    TEXT NOT NULL DEFAULT '',
    UNIQUE(plan_id, player_id)
);

-- Extra viewers granted access to a plan beyond its owner, admins, and invited roster
-- (e.g. someone helping coordinate who isn't actually playing).
CREATE TABLE IF NOT EXISTS plan_access (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id   INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    UNIQUE(plan_id, player_id)
);

CREATE INDEX IF NOT EXISTS idx_matches_game ON matches(game, played_on);
CREATE INDEX IF NOT EXISTS idx_participants_match ON participants(match_id);
CREATE INDEX IF NOT EXISTS idx_participants_player ON participants(player_id);
CREATE INDEX IF NOT EXISTS idx_game_fields_game ON game_fields(game_key, scope, position);
CREATE INDEX IF NOT EXISTS idx_plans_owner ON plans(owner_id);
CREATE INDEX IF NOT EXISTS idx_plan_players_plan ON plan_players(plan_id);
CREATE INDEX IF NOT EXISTS idx_plan_players_player ON plan_players(player_id);
CREATE INDEX IF NOT EXISTS idx_plan_access_plan ON plan_access(plan_id);
CREATE INDEX IF NOT EXISTS idx_plan_access_player ON plan_access(player_id);
"""

PARTICIPANTS_TABLE = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS participants"):SCHEMA.index("CREATE INDEX IF NOT EXISTS idx_matches_game")]


def db_path() -> str:
    return os.environ.get("DB_PATH", "data/stats.db")


@contextmanager
def connect():
    path = db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _columns(conn, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        # Databases created before admins existed need the column added.
        if "is_admin" not in _columns(conn, "players"):
            conn.execute("ALTER TABLE players ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
        # decanID single sign-on links a player to an identity by (issuer, subject).
        for col in ("oidc_issuer", "oidc_subject"):
            if col not in _columns(conn, "players"):
                conn.execute(f"ALTER TABLE players ADD COLUMN {col} TEXT")
        # API tokens carry a permission ("read" or "write", in the `scope` column); older ones are read tokens.
        if "scope" not in _columns(conn, "api_tokens"):
            conn.execute("ALTER TABLE api_tokens ADD COLUMN scope TEXT NOT NULL DEFAULT 'read'")
        conn.execute("UPDATE api_tokens SET scope = 'write' WHERE scope = 'import'")  # (briefly a separate purpose)
        # An admin's "force link": the next verified sign-in with this decanID email is tied to the player.
        if "link_email_key" not in _columns(conn, "players"):
            conn.execute("ALTER TABLE players ADD COLUMN link_email_key TEXT")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_players_oidc "
            "ON players(oidc_issuer, oidc_subject) WHERE oidc_subject IS NOT NULL"
        )
        # Databases created before location details existed need the columns added.
        loc_cols = _columns(conn, "locations")
        for col in ("type", "street", "city", "region", "postal_code"):
            if col not in loc_cols:
                conn.execute(f"ALTER TABLE locations ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
        match_cols = _columns(conn, "matches")
        if "location_id" not in match_cols:
            conn.execute("ALTER TABLE matches ADD COLUMN location_id INTEGER REFERENCES locations(id)")
        if "duration_seconds" not in match_cols:
            conn.execute("ALTER TABLE matches ADD COLUMN duration_seconds INTEGER")
        if "played_at" not in match_cols:
            conn.execute("ALTER TABLE matches ADD COLUMN played_at TEXT")
        if "synced_at" not in _columns(conn, "games"):
            conn.execute("ALTER TABLE games ADD COLUMN synced_at TEXT")
        # Plans from before the Ravenswood Table showed them had no time zone, Storyteller, script, lobby or answers.
        plan_cols = _columns(conn, "plans")
        for col, kind in (("time_zone", "TEXT NOT NULL DEFAULT ''"), ("storyteller_id", "INTEGER REFERENCES players(id) ON DELETE SET NULL"),
                          ("script", "TEXT NOT NULL DEFAULT ''"), ("lobby", "TEXT NOT NULL DEFAULT ''")):
            if col not in plan_cols:
                conn.execute(f"ALTER TABLE plans ADD COLUMN {col} {kind}")
        if "answer" not in _columns(conn, "plan_players"):
            conn.execute("ALTER TABLE plan_players ADD COLUMN answer TEXT NOT NULL DEFAULT ''")
        # Older participants required a player and had no guest, non-player, score or rank.
        # SQLite can't drop NOT NULL in place, so rebuild the table and keep the rows.
        if "label" not in _columns(conn, "participants"):
            conn.execute("DROP INDEX IF EXISTS idx_participants_match")
            conn.execute("DROP INDEX IF EXISTS idx_participants_player")
            conn.execute("ALTER TABLE participants RENAME TO participants_old")
            conn.executescript(PARTICIPANTS_TABLE)
            conn.execute(
                """INSERT INTO participants (id, match_id, player_id, won, details)
                   SELECT id, match_id, player_id, won, details FROM participants_old"""
            )
            conn.execute("DROP TABLE participants_old")
            conn.executescript(SCHEMA)


# ---- names and display ---------------------------------------------------

def norm(text: str) -> str:
    """Comparison key for names and emails: NFC, single spaces, case-folded."""
    return " ".join(unicodedata.normalize("NFC", text).split()).casefold()


def display_name(first: str, last: str, nickname: str) -> str:
    name = f"{first} {last}".strip()
    return f"{name} ({nickname})" if nickname else name


def _player(row) -> dict:
    return {
        "id": row["id"],
        "first_name": row["first_name"],
        "last_name": row["last_name"],
        "nickname": row["nickname"],
        "email": row["email"],
        "phone": row["phone"],
        "notes": row["notes"],
        "show_email": bool(row["show_email"]),
        "show_phone": bool(row["show_phone"]),
        "is_admin": bool(row["is_admin"]),
        "display": display_name(row["first_name"], row["last_name"], row["nickname"]),
        "has_login": row["oidc_subject"] is not None,
        "link_email": row["link_email_key"],
    }


# ---- players -------------------------------------------------------------

def list_players() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM players ORDER BY first_key, last_key, nick_key"
        ).fetchall()
    return [_player(r) for r in rows]


def get_player(player_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
    return _player(row) if row else None


def email_in_use(email_key: str, exclude_id: int | None) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM players WHERE email_key = ? AND id != ?",
            (email_key, exclude_id or 0),
        ).fetchone()
    return row is not None


def save_player(fields: dict, player_id: int | None = None) -> int:
    columns = list(fields)
    values = [fields[c] for c in columns]
    with connect() as conn:
        if player_id is None:
            placeholders = ", ".join("?" for _ in columns)
            cur = conn.execute(
                f"INSERT INTO players ({', '.join(columns)}) VALUES ({placeholders})", values
            )
            return cur.lastrowid
        assignments = ", ".join(f"{c} = ?" for c in columns)
        conn.execute(f"UPDATE players SET {assignments} WHERE id = ?", [*values, player_id])
    return player_id


def create_unlinked_player(label: str) -> int:
    """Add a player known only by name (for example someone typed into a plan or imported).

    They have no email yet, so the unique email key is a placeholder that can never match a real
    address. An admin sets the real email on the player's page; when that person later signs in
    with decanID using that email, the record is linked to their account."""
    parts = " ".join(label.split()).split(" ")
    first, last = parts[0], " ".join(parts[1:])
    return save_player({
        "first_name": first, "last_name": last, "nickname": "", "email": "", "phone": "", "notes": "",
        "first_key": norm(first), "last_key": norm(last), "nick_key": "",
        "email_key": f"unlinked:{uuid.uuid4().hex}",
    })


def find_player_ids_by_label(label: str) -> list[int]:
    """Player ids whose display name matches a label. More than one means the label is ambiguous."""
    wanted = norm(label)
    return [p["id"] for p in list_players() if norm(p["display"]) == wanted]


def set_admin(player_id: int, is_admin: bool) -> None:
    with connect() as conn:
        conn.execute("UPDATE players SET is_admin = ? WHERE id = ?", (int(is_admin), player_id))


def admin_count() -> int:
    with connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM players WHERE is_admin = 1").fetchone()
    return row["n"]


def set_forced_link(player_id: int, email: str) -> str | None:
    """Admin "force link": tie an unlinked player to the decanID account that signs in with `email`,
    whatever the player's own email is. An empty email clears a pending link. Returns an error
    message, or None on success."""
    key = norm(email)
    with connect() as conn:
        row = conn.execute("SELECT oidc_subject FROM players WHERE id = ?", (player_id,)).fetchone()
        if row is None:
            return "Player not found."
        if row["oidc_subject"] is not None:
            return "This player is already linked to a decanID account."
        if key:
            if "@" not in key:
                return "Enter the email address of the decanID account."
            taken = conn.execute(
                "SELECT id FROM players WHERE link_email_key = ? AND id != ?", (key, player_id)
            ).fetchone()
            if taken is not None:
                return "Another player is already waiting to be linked to that decanID email."
        conn.execute("UPDATE players SET link_email_key = ? WHERE id = ?", (key or None, player_id))
    return None


def sso_player(issuer: str, subject: str, email: str, names: tuple[str, str], is_admin: bool) -> int | None:
    """The player for a decanID identity, or None if it can't be tied to one yet.

    A known (issuer, subject) signs in as before. A first sign-in links the existing player
    with the same email, or creates one when nobody has that email. The caller must only pass
    an email decanID has verified, since the link is made on the strength of it. Admin
    rights follow decanID's group on every sign-in."""
    email_key = norm(email)
    with connect() as conn:
        row = conn.execute(
            "SELECT id FROM players WHERE oidc_issuer = ? AND oidc_subject = ?", (issuer, subject)
        ).fetchone()
        if row is None and email_key:
            # A forced link set by an admin wins over matching on the player's own email.
            row = conn.execute(
                "SELECT id, oidc_subject FROM players WHERE link_email_key = ? AND oidc_subject IS NULL",
                (email_key,),
            ).fetchone()
            if row is None:
                row = conn.execute(
                    "SELECT id, oidc_subject FROM players WHERE email_key = ?", (email_key,)
                ).fetchone()
            if row is not None and row["oidc_subject"] is not None:
                return None  # that email already belongs to a different decanID account
            if row is not None:
                conn.execute(
                    "UPDATE players SET oidc_issuer = ?, oidc_subject = ?, link_email_key = NULL WHERE id = ?",
                    (issuer, subject, row["id"]),
                )
        if row is None:
            if not email_key:
                return None
            first, last = names
            cur = conn.execute(
                "INSERT INTO players (first_name, last_name, email, first_key, last_key, email_key,"
                " oidc_issuer, oidc_subject) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (first, last, email.strip(), norm(first), norm(last), email_key, issuer, subject),
            )
            row = {"id": cur.lastrowid}
        conn.execute("UPDATE players SET is_admin = ? WHERE id = ?", (int(is_admin), row["id"]))
        return row["id"]


def delete_player(player_id: int) -> None:
    """Remove the player record. Past matches keep their history: the player's name is
    frozen onto each participant row as a label, same as a guest with no profile."""
    with connect() as conn:
        row = conn.execute(
            "SELECT first_name, last_name, nickname FROM players WHERE id = ?", (player_id,)
        ).fetchone()
        if row is None:
            return
        label = display_name(row["first_name"], row["last_name"], row["nickname"])
        conn.execute(
            "UPDATE participants SET player_id = NULL, label = ? WHERE player_id = ?",
            (label, player_id),
        )
        conn.execute("DELETE FROM players WHERE id = ?", (player_id,))


# ---- locations -----------------------------------------------------------

def _location(row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "type": row["type"],
        "street": row["street"],
        "city": row["city"],
        "region": row["region"],
        "postal_code": row["postal_code"],
    }


def list_locations() -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM locations ORDER BY name_key").fetchall()
    return [_location(r) for r in rows]


def get_location(location_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM locations WHERE id = ?", (location_id,)).fetchone()
    return _location(row) if row else None


def location_id_for(name: str) -> int | None:
    """Find or create the location with this name. Blank names mean no location."""
    name = " ".join(name.split())
    if not name:
        return None
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO locations (name, name_key) VALUES (?, ?)", (name, norm(name))
        )
        row = conn.execute("SELECT id FROM locations WHERE name_key = ?", (norm(name),)).fetchone()
    return row["id"]


def location_name(location_id: int) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT name FROM locations WHERE id = ?", (location_id,)).fetchone()
    return row["name"] if row else None


def save_location(fields: dict, location_id: int | None = None) -> tuple[int | None, str | None]:
    """Create or update a location. Returns (id, error); id is None on error."""
    name = " ".join((fields.get("name") or "").split())
    if not name:
        return None, "Name is required."
    with connect() as conn:
        clash = conn.execute(
            "SELECT id FROM locations WHERE name_key = ? AND id != ?",
            (norm(name), location_id or 0),
        ).fetchone()
        if clash:
            return None, f"Another location is already called “{name}”."
        values = (
            name,
            norm(name),
            fields.get("type") or "",
            fields.get("street") or "",
            fields.get("city") or "",
            fields.get("region") or "",
            fields.get("postal_code") or "",
        )
        if location_id is None:
            cur = conn.execute(
                """INSERT INTO locations (name, name_key, type, street, city, region, postal_code)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                values,
            )
            location_id = cur.lastrowid
        else:
            conn.execute(
                """UPDATE locations SET name = ?, name_key = ?, type = ?, street = ?, city = ?,
                   region = ?, postal_code = ? WHERE id = ?""",
                values + (location_id,),
            )
    return location_id, None


def delete_location(location_id: int) -> None:
    """Remove the location. Matches that used it keep their history, just without a location."""
    with connect() as conn:
        conn.execute("UPDATE matches SET location_id = NULL WHERE location_id = ?", (location_id,))
        conn.execute("DELETE FROM locations WHERE id = ?", (location_id,))


# ---- matches -------------------------------------------------------------

def _insert_participants(conn, match_id: int, participants: list[dict]) -> None:
    conn.executemany(
        """INSERT INTO participants
           (match_id, player_id, label, is_player, won, score, rank, details)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                match_id,
                p["player_id"],
                p.get("label", ""),
                int(p.get("is_player", True)),
                int(p["won"]),
                p.get("score"),
                p.get("rank"),
                json.dumps(p["details"]),
            )
            for p in participants
        ],
    )


def insert_match(
    game: str,
    played_on: str,
    details: dict,
    participants: list[dict],
    played_at: str | None = None,
    location_id: int | None = None,
    duration_seconds: int | None = None,
) -> int:
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO matches (game, played_on, played_at, details, location_id, duration_seconds)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (game, played_on, played_at, json.dumps(details), location_id, duration_seconds),
        )
        match_id = cur.lastrowid
        _insert_participants(conn, match_id, participants)
    return match_id


def load_added_games() -> list[dict]:
    """Games added from BoardGameGeek search (not defined in code)."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT key, name, bgg_id, year, designers, thumbnail, synced_at FROM games ORDER BY name"
        ).fetchall()
    return [
        {**dict(r), "designers": json.loads(r["designers"])} for r in rows
    ]


def save_added_game(key: str, name: str, bgg_id: int, year: str | None,
                    designers: list[str], thumbnail: str | None) -> None:
    """Add a game, or refresh an existing one's cached BGG details. Either way, stamps synced_at."""
    with connect() as conn:
        conn.execute(
            """INSERT INTO games (key, name, bgg_id, year, designers, thumbnail, synced_at)
               VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
               ON CONFLICT(key) DO UPDATE SET
                   name = excluded.name, bgg_id = excluded.bgg_id, year = excluded.year,
                   designers = excluded.designers, thumbnail = excluded.thumbnail,
                   synced_at = excluded.synced_at""",
            (key, name, bgg_id, year, json.dumps(designers), thumbnail),
        )


def delete_added_game(key: str) -> None:
    """Remove a BGG-added game. Its matches are untouched: they key off this same string,
    so re-adding the same BGG game (same key) relinks them automatically."""
    with connect() as conn:
        conn.execute("DELETE FROM games WHERE key = ?", (key,))


# ---- custom game template fields ------------------------------------------

def _game_field(row) -> dict:
    return {
        "id": row["id"],
        "game_key": row["game_key"],
        "scope": row["scope"],
        "name": row["name"],
        "label": row["label"],
        "kind": row["kind"],
        "options": json.loads(row["options"]),
        "required": bool(row["required"]),
        "position": row["position"],
    }


def list_game_fields(game_key: str, scope: str | None = None) -> list[dict]:
    sql = "SELECT * FROM game_fields WHERE game_key = ?"
    args: list = [game_key]
    if scope is not None:
        sql += " AND scope = ?"
        args.append(scope)
    sql += " ORDER BY position, id"
    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [_game_field(r) for r in rows]


def get_game_field(field_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM game_fields WHERE id = ?", (field_id,)).fetchone()
    return _game_field(row) if row else None


def save_game_field(
    game_key: str, scope: str, name: str, label: str, kind: str,
    options: list[str], required: bool, field_id: int | None = None,
) -> int:
    with connect() as conn:
        if field_id is None:
            position = conn.execute(
                "SELECT COALESCE(MAX(position), -1) + 1 AS n FROM game_fields "
                "WHERE game_key = ? AND scope = ?",
                (game_key, scope),
            ).fetchone()["n"]
            cur = conn.execute(
                """INSERT INTO game_fields (game_key, scope, name, label, kind, options, required, position)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (game_key, scope, name, label, kind, json.dumps(options), int(required), position),
            )
            return cur.lastrowid
        conn.execute(
            """UPDATE game_fields SET name = ?, label = ?, kind = ?, options = ?, required = ?
               WHERE id = ?""",
            (name, label, kind, json.dumps(options), int(required), field_id),
        )
    return field_id


def delete_game_field(field_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM game_fields WHERE id = ?", (field_id,))


def move_game_field(field_id: int, direction: str) -> None:
    """Swap position with the previous (direction='up') or next ('down') field in its scope."""
    with connect() as conn:
        field = conn.execute("SELECT * FROM game_fields WHERE id = ?", (field_id,)).fetchone()
        if field is None:
            return
        op = "<" if direction == "up" else ">"
        order = "DESC" if direction == "up" else "ASC"
        neighbor = conn.execute(
            f"""SELECT * FROM game_fields WHERE game_key = ? AND scope = ? AND position {op} ?
                ORDER BY position {order} LIMIT 1""",
            (field["game_key"], field["scope"], field["position"]),
        ).fetchone()
        if neighbor is None:
            return
        conn.execute("UPDATE game_fields SET position = ? WHERE id = ?", (neighbor["position"], field["id"]))
        conn.execute("UPDATE game_fields SET position = ? WHERE id = ?", (field["position"], neighbor["id"]))


# ---- API tokens ------------------------------------------------------------

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime())


API_TOKEN_PERMISSIONS = {"read": "Read", "write": "Read / Write"}


def create_api_token(name: str, created_by: int | None, permission: str = "read") -> str:
    """Make an API token. "read" can use the stats API; "write" can also send results in (the import routes), so any app
    can use one. The name is only a label, so any text and repeats are fine. Only the hash is stored, so the returned
    value is shown once."""
    if permission not in API_TOKEN_PERMISSIONS:
        raise ValueError("Unknown permission.")
    token = "gs_" + secrets.token_urlsafe(32)
    with connect() as conn:
        conn.execute(
            "INSERT INTO api_tokens (name, token_hash, prefix, created_by, created_at, scope) VALUES (?, ?, ?, ?, ?, ?)",
            (name.strip()[:60] or "Unnamed token", _token_hash(token), token[:7], created_by, _now(), permission),
        )
    return token


def check_api_token(token: str, need: str = "read") -> bool:
    """Whether this is a live token that may do `need`: a read-write token can do everything a read token can."""
    if not token:
        return False
    allowed = ("read", "write") if need == "read" else ("write",)
    with connect() as conn:
        row = conn.execute(
            f"SELECT id FROM api_tokens WHERE token_hash = ? AND scope IN ({','.join('?' * len(allowed))})",
            (_token_hash(token), *allowed),
        ).fetchone()
        if row is not None:
            conn.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (_now(), row["id"]))
    return row is not None


def list_api_tokens() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, name, prefix, created_at, last_used_at, scope FROM api_tokens ORDER BY id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def revoke_api_token(token_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))


def get_setting(key: str) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_setting(key: str, value: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def recently_played_games(limit: int = 10) -> list[str]:
    """Game keys with at least one match, most recently played first."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT game FROM matches "
            "GROUP BY game ORDER BY MAX(played_on || ' ' || COALESCE(played_at, '')) DESC "
            "LIMIT ?",
            (limit,),
        ).fetchall()
    return [r["game"] for r in rows]


def update_match(
    match_id: int,
    played_on: str,
    details: dict,
    participants: list[dict],
    played_at: str | None = None,
    location_id: int | None = None,
    duration_seconds: int | None = None,
) -> None:
    with connect() as conn:
        conn.execute(
            """UPDATE matches SET played_on = ?, played_at = ?, details = ?, location_id = ?,
                   duration_seconds = ? WHERE id = ?""",
            (played_on, played_at, json.dumps(details), location_id, duration_seconds, match_id),
        )
        conn.execute("DELETE FROM participants WHERE match_id = ?", (match_id,))
        _insert_participants(conn, match_id, participants)


def delete_match(game: str, match_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM matches WHERE id = ? AND game = ?", (match_id, game))


def load_matches(
    game: str | None = None, limit: int | None = None, match_id: int | None = None
) -> list[dict]:
    """Return matches (newest first) with their participants attached."""
    sql = """SELECT m.id, m.game, m.played_on, m.played_at, m.details, m.duration_seconds,
                    m.location_id, l.name AS location
             FROM matches m LEFT JOIN locations l ON l.id = m.location_id"""
    clauses: list[str] = []
    args: list = []
    if game is not None:
        clauses.append("m.game = ?")
        args.append(game)
    if match_id is not None:
        clauses.append("m.id = ?")
        args.append(match_id)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY m.played_on DESC, m.played_at DESC, m.id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        args.append(limit)

    with connect() as conn:
        rows = conn.execute(sql, args).fetchall()
        ids = [r["id"] for r in rows]
        participants: dict[int, list[dict]] = {i: [] for i in ids}
        if ids:
            placeholders = ",".join("?" * len(ids))
            part_rows = conn.execute(
                f"""SELECT p.match_id, p.player_id, p.label, p.is_player, p.won, p.score, p.rank,
                           p.details, pl.first_name, pl.last_name, pl.nickname
                    FROM participants p LEFT JOIN players pl ON pl.id = p.player_id
                    WHERE p.match_id IN ({placeholders}) ORDER BY p.id""",
                ids,
            ).fetchall()
            for p in part_rows:
                if p["player_id"] is not None:
                    name = display_name(p["first_name"], p["last_name"], p["nickname"])
                else:
                    name = p["label"]
                participants[p["match_id"]].append(
                    {
                        "player_id": p["player_id"],
                        "player": name,
                        "label": p["label"],
                        "is_player": bool(p["is_player"]),
                        "won": bool(p["won"]),
                        "score": p["score"],
                        "rank": p["rank"],
                        "details": json.loads(p["details"]),
                    }
                )

        orbit = {}
        if ids:
            orbit = {
                o["match_id"]: json.loads(o["data"])
                for o in conn.execute(
                    f"SELECT match_id, data FROM orbit_matches WHERE match_id IN ({placeholders})", ids
                )
            }

    return [
        {
            "orbit": orbit.get(r["id"]),
            "id": r["id"],
            "game": r["game"],
            "played_on": r["played_on"],
            "played_at": r["played_at"],
            "details": json.loads(r["details"]),
            "duration_seconds": r["duration_seconds"],
            "location_id": r["location_id"],
            "location": r["location"],
            "participants": participants[r["id"]],
        }
        for r in rows
    ]


# ---- planning --------------------------------------------------------------

def _plan(row) -> dict:
    return {
        "id": row["id"],
        "owner_id": row["owner_id"],
        "game": row["game"],
        "planned_on": row["planned_on"],
        "planned_at": row["planned_at"],
        "notes": row["notes"],
        "chores": json.loads(row["chores"]),
        "food": json.loads(row["food"]),
        "time_zone": row["time_zone"],
        "storyteller_id": row["storyteller_id"],
        "script": json.loads(row["script"]) if row["script"] else None,
        "lobby": row["lobby"],
    }


def list_plans(viewer_id: int, is_admin: bool) -> list[dict]:
    """Plans visible to this viewer: everything for an admin, otherwise only plans
    they own, run as Storyteller or were invited to — a plan is invisible to anyone else."""
    with connect() as conn:
        if is_admin:
            rows = conn.execute(
                "SELECT * FROM plans ORDER BY planned_on DESC, id DESC"
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT DISTINCT p.* FROM plans p
                   LEFT JOIN plan_players pp ON pp.plan_id = p.id AND pp.player_id = ?
                   WHERE p.owner_id = ? OR p.storyteller_id = ? OR pp.invited = 1
                   ORDER BY p.planned_on DESC, p.id DESC""",
                (viewer_id, viewer_id, viewer_id),
            ).fetchall()
    return [_plan(r) for r in rows]


def get_plan(plan_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
    return _plan(row) if row else None


def plan_roster(plan_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT pl.id AS player_id, pl.first_name, pl.last_name, pl.nickname,
                      pp.invited, pp.confirmed, pp.answer
               FROM plan_players pp JOIN players pl ON pl.id = pp.player_id
               WHERE pp.plan_id = ? ORDER BY pl.first_key, pl.last_key, pl.nick_key""",
            (plan_id,),
        ).fetchall()
    return [
        {
            "player_id": r["player_id"],
            "display": display_name(r["first_name"], r["last_name"], r["nickname"]),
            "invited": bool(r["invited"]),
            "confirmed": bool(r["confirmed"]),
            "answer": r["answer"] or ("yes" if r["confirmed"] else ""),
        }
        for r in rows
    ]


def is_invited(plan_id: int, player_id: int) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT invited FROM plan_players WHERE plan_id = ? AND player_id = ?",
            (plan_id, player_id),
        ).fetchone()
    return bool(row and row["invited"])


def save_plan(
    owner_id: int,
    game: str,
    planned_on: str,
    planned_at: str | None,
    notes: str,
    chores: list[dict],
    food: list[dict],
    invited_ids: list[int],
    plan_id: int | None = None,
    **more,
) -> int:
    """Create or update a plan's details and its invited roster. Players kept on the
    roster keep whatever confirmation they already had; anyone dropped loses it too,
    since a dropped invite means they were never asked for this round. `more`: time_zone, storyteller_id
    and script; what is not given stays as it was."""
    with connect() as conn:
        if plan_id is None:
            cur = conn.execute(
                """INSERT INTO plans (owner_id, game, planned_on, planned_at, notes, chores, food)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (owner_id, game, planned_on, planned_at, notes, json.dumps(chores), json.dumps(food)),
            )
            plan_id = cur.lastrowid
        else:
            conn.execute(
                """UPDATE plans SET game = ?, planned_on = ?, planned_at = ?, notes = ?,
                       chores = ?, food = ? WHERE id = ?""",
                (game, planned_on, planned_at, notes, json.dumps(chores), json.dumps(food), plan_id),
            )
        existing = {
            r["player_id"]: (r["confirmed"], r["answer"])
            for r in conn.execute(
                "SELECT player_id, confirmed, answer FROM plan_players WHERE plan_id = ?", (plan_id,)
            ).fetchall()
        }
        conn.execute("DELETE FROM plan_players WHERE plan_id = ?", (plan_id,))
        conn.executemany(
            "INSERT INTO plan_players (plan_id, player_id, invited, confirmed, answer) VALUES (?, ?, 1, ?, ?)",
            [(plan_id, pid, *existing.get(pid, (0, ""))) for pid in invited_ids],
        )
        if "script" in more:
            more["script"] = json.dumps(more["script"]) if more["script"] else ""
        for col in ("time_zone", "storyteller_id", "script"):
            if col in more:
                conn.execute(f"UPDATE plans SET {col} = ? WHERE id = ?", (more[col], plan_id))
    return plan_id


def plan_access_ids(plan_id: int) -> list[int]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT player_id FROM plan_access WHERE plan_id = ?", (plan_id,)
        ).fetchall()
    return [r["player_id"] for r in rows]


def has_plan_access(plan_id: int, player_id: int) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM plan_access WHERE plan_id = ? AND player_id = ?", (plan_id, player_id)
        ).fetchone()
    return row is not None


def set_plan_access(plan_id: int, player_ids: list[int]) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM plan_access WHERE plan_id = ?", (plan_id,))
        conn.executemany(
            "INSERT INTO plan_access (plan_id, player_id) VALUES (?, ?)",
            [(plan_id, pid) for pid in set(player_ids)],
        )


def set_confirmed(plan_id: int, player_id: int, confirmed: bool) -> None:
    with connect() as conn:
        conn.execute(
            "UPDATE plan_players SET confirmed = ?, answer = ? WHERE plan_id = ? AND player_id = ?",
            (int(confirmed), "yes" if confirmed else "", plan_id, player_id),
        )


def set_answer(plan_id: int, player_id: int, answer: str) -> None:
    """yes, maybe or no. Only a yes counts as confirmed."""
    with connect() as conn:
        conn.execute(
            "UPDATE plan_players SET confirmed = ?, answer = ? WHERE plan_id = ? AND player_id = ?",
            (int(answer == "yes"), answer, plan_id, player_id),
        )


def set_lobby(plan_id: int, lobby: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE plans SET lobby = ? WHERE id = ?", (lobby, plan_id))


def clone_plan(plan_id: int, owner_id: int) -> int | None:
    """Copy a plan's game, roster, chores and food for a future game night. The date is
    left blank (the new plan needs its own) and every confirmation resets to pending."""
    plan = get_plan(plan_id)
    if plan is None:
        return None
    invited_ids = [r["player_id"] for r in plan_roster(plan_id) if r["invited"]]
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO plans (owner_id, game, planned_on, planned_at, notes, chores, food, time_zone, storyteller_id, script)
               VALUES (?, ?, '', NULL, ?, ?, ?, ?, ?, ?)""",
            (owner_id, plan["game"], plan["notes"], json.dumps(plan["chores"]), json.dumps(plan["food"]),
             plan["time_zone"], plan["storyteller_id"], json.dumps(plan["script"]) if plan["script"] else ""),
        )
        new_id = cur.lastrowid
        conn.executemany(
            "INSERT INTO plan_players (plan_id, player_id, invited, confirmed) VALUES (?, ?, 1, 0)",
            [(new_id, pid) for pid in invited_ids],
        )
        conn.executemany(
            "INSERT INTO plan_access (plan_id, player_id) VALUES (?, ?)",
            [(new_id, pid) for pid in plan_access_ids(plan_id)],
        )
    return new_id


def delete_plan(plan_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))


def tabletop_match_id(tabletop_id: str) -> int | None:
    with connect() as conn:
        row = conn.execute("SELECT match_id FROM tabletop_matches WHERE tabletop_id = ?", (tabletop_id,)).fetchone()
    return row["match_id"] if row else None


def link_tabletop_match(match_id: int, tabletop_id: str) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO tabletop_matches (match_id, tabletop_id) VALUES (?, ?)", (match_id, tabletop_id))


def player_ids_by_email(email: str) -> list[int]:
    key = norm(email)
    if not key:
        return []
    with connect() as conn:
        return [r["id"] for r in conn.execute("SELECT id FROM players WHERE email_key = ?", (key,)).fetchall()]


def create_player_with_email(first: str, last: str, email: str) -> int:
    """A player added from another app. Their email is stored, so the first time they sign in with
    decanID using it, sign-in links to this record (see sso_player) and their games are already there."""
    return save_player({
        "first_name": first, "last_name": last, "nickname": "", "email": email.strip(), "phone": "", "notes": "",
        "first_key": norm(first), "last_key": norm(last), "nick_key": "", "email_key": norm(email),
    })


def match_row(match_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT details, location_id, played_at, played_on, duration_seconds FROM matches WHERE id = ?", (match_id,)
        ).fetchone()
    return {**dict(row), "details": json.loads(row["details"] or "{}")} if row else None


def count_matches_on(game: str, played_on: str) -> int:
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM matches WHERE game = ? AND played_on = ?", (game, played_on)).fetchone()["n"]


def orbit_match_id(orbit_game_id: str) -> int | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT match_id FROM orbit_matches WHERE orbit_game_id = ?", (orbit_game_id,)
        ).fetchone()
    return row["match_id"] if row else None


def save_orbit_data(match_id: int, orbit_game_id: str, data: dict) -> None:
    with connect() as conn:
        conn.execute(
            """INSERT INTO orbit_matches (match_id, orbit_game_id, data) VALUES (?, ?, ?)
               ON CONFLICT(orbit_game_id) DO UPDATE SET data = excluded.data, imported_at = datetime('now')""",
            (match_id, orbit_game_id, json.dumps(data)),
        )
