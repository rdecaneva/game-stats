"""Scheduled and on-demand database backups.

Snapshots are dated folders (YYYYMMDD-HHMMSS/stats.db plus secret.key) under BACKUP_DIR, the
same layout the other apps use on the NAS. BACKUP_DIR counts as configured only when a `.nas`
marker file sits at its root, so a NAS that failed to mount (leaving Docker's empty auto-created
directory) never silently receives backups on the container's own disk.

The schedule (on/off, time of day, days kept) lives in the settings table and is edited from
/admin. `scheduler()` runs for the life of the app and takes at most one backup a day.
"""
import asyncio
import os
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from . import db

MARKER = ".nas"
STAMP_RE = re.compile(r"^\d{8}-\d{6}$")
DEFAULT_TIME = "03:45"
DEFAULT_KEEP_DAYS = 14

_lock = asyncio.Lock()


def backup_dir() -> Path | None:
    value = os.environ.get("BACKUP_DIR")
    return Path(value) if value else None


def configured() -> bool:
    d = backup_dir()
    return bool(d and (d / MARKER).exists())


def settings() -> dict:
    keep = db.get_setting("backup_keep_days") or ""
    return {
        "enabled": db.get_setting("backup_enabled") == "1",
        "time": db.get_setting("backup_time") or DEFAULT_TIME,
        "keep_days": int(keep) if keep.isdigit() and int(keep) > 0 else DEFAULT_KEEP_DAYS,
        "last_run": db.get_setting("backup_last_run") or "",
        "last_result": db.get_setting("backup_last_result") or "",
    }


def save_settings(enabled: bool, time: str, keep_days: str) -> str | None:
    """Store the schedule. Returns an error message, or None when saved."""
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", time or ""):
        return "Time must look like 03:45."
    if not keep_days.isdigit() or not 1 <= int(keep_days) <= 3650:
        return "Days to keep must be a whole number of at least 1."
    db.set_setting("backup_enabled", "1" if enabled else "0")
    db.set_setting("backup_time", time)
    db.set_setting("backup_keep_days", str(int(keep_days)))
    return None


def _stamp_time(name: str) -> datetime:
    return datetime.strptime(name, "%Y%m%d-%H%M%S")


def list_backups() -> list[dict]:
    d = backup_dir()
    if not configured():
        return []
    out = []
    for entry in d.iterdir():
        db_file = entry / "stats.db"
        if STAMP_RE.match(entry.name) and db_file.is_file():  # skips .partial folders
            out.append({"name": entry.name, "time": _stamp_time(entry.name), "size": db_file.stat().st_size})
    return sorted(out, key=lambda b: b["time"], reverse=True)


def _prune(keep_days: int) -> None:
    cutoff = datetime.now().timestamp() - keep_days * 86400
    for b in list_backups():
        if b["time"].timestamp() < cutoff:
            shutil.rmtree(backup_dir() / b["name"], ignore_errors=True)


def _write_snapshot() -> str:
    if not configured():
        raise RuntimeError("Backup storage is not configured: BACKUP_DIR is unset or the NAS marker file is missing.")
    name = datetime.now().strftime("%Y%m%d-%H%M%S")
    final = backup_dir() / name
    partial = backup_dir() / f"{name}.partial"
    partial.mkdir(parents=True, exist_ok=True)
    try:
        src = sqlite3.connect(db.db_path())
        dst = sqlite3.connect(partial / "stats.db")
        try:
            src.backup(dst)  # online backup: safe while the app is writing
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("The backup failed its integrity check.")
        finally:
            dst.close()
            src.close()
        key = Path(db.db_path()).parent / "secret.key"
        if key.is_file():
            shutil.copy2(key, partial / "secret.key")
        partial.chmod(0o700)
        partial.rename(final)
    except Exception:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    _prune(settings()["keep_days"])
    (backup_dir() / "lastbackup.txt").write_text(f"last backup was {datetime.now():%c}\n")
    return name


def run_now() -> tuple[bool, str]:
    """Take a backup and record the outcome. Returns (ok, message)."""
    try:
        name = _write_snapshot()
        ok, message = True, f"Saved {name}"
    except Exception as exc:  # shown on the admin page, so keep it readable
        ok, message = False, str(exc) or exc.__class__.__name__
    db.set_setting("backup_last_run", datetime.now().strftime("%Y-%m-%d %H:%M"))
    db.set_setting("backup_last_result", ("ok: " if ok else "failed: ") + message)
    return ok, message


def due(now: datetime) -> bool:
    s = settings()
    if not s["enabled"] or now.strftime("%H:%M") < s["time"]:
        return False
    return not s["last_run"].startswith(now.strftime("%Y-%m-%d"))


async def scheduler() -> None:
    """Check once a minute; the first check at or after the set time takes the day's backup.
    A failed run still counts as the day's attempt, so a down NAS isn't hammered every minute."""
    while True:
        try:
            if due(datetime.now()):
                async with _lock:
                    await asyncio.to_thread(run_now)
        except Exception:
            pass
        await asyncio.sleep(60)
