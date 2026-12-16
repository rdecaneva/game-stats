from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import backups, db
from app.main import app

from .conftest import sign_in


@pytest.fixture
def client(tmp_path, monkeypatch):
    nas = tmp_path / "nas"
    nas.mkdir()
    monkeypatch.setenv("DB_PATH", str(tmp_path / "data" / "test.db"))
    monkeypatch.setenv("SECRET_KEY", "test-secret")
    monkeypatch.setenv("BACKUP_DIR", str(nas))
    with TestClient(app) as c:
        db.create_unlinked_player("Ryan Test")
        yield c


def test_backups_refuse_a_directory_without_the_nas_marker(client, tmp_path):
    ok, message = backups.run_now()
    assert not ok and "not configured" in message
    assert list((tmp_path / "nas").iterdir()) == []


def test_run_now_writes_a_listed_snapshot(client, tmp_path):
    (tmp_path / "nas" / ".nas").touch()
    ok, _ = backups.run_now()
    assert ok
    [snapshot] = backups.list_backups()
    assert (tmp_path / "nas" / snapshot["name"] / "stats.db").is_file()
    assert backups.settings()["last_result"].startswith("ok")


def test_schedule_is_due_once_a_day_after_the_set_time(client):
    assert backups.save_settings(True, "03:45", "14") is None
    assert not backups.due(datetime(2026, 12, 16, 3, 44))
    assert backups.due(datetime(2026, 12, 16, 3, 45))
    db.set_setting("backup_last_run", "2026-12-16 03:45")
    assert not backups.due(datetime(2026, 12, 16, 9, 0))
    assert backups.due(datetime(2026, 12, 17, 3, 45))
    backups.save_settings(False, "03:45", "14")
    assert not backups.due(datetime(2026, 12, 17, 9, 0))


def test_schedule_rejects_bad_values(client):
    assert backups.save_settings(True, "25:00", "14")
    assert backups.save_settings(True, "03:45", "0")


def test_admin_page_saves_the_schedule(client):
    sign_in(client, 1)
    assert client.post("/admin/backups/schedule", data={"time": "05:30", "keep_days": "7"}).status_code == 403
    db.set_admin(1, True)
    client.post("/admin/backups/schedule", data={"enabled": "on", "time": "05:30", "keep_days": "7"})
    page = client.get("/admin").text
    assert 'value="05:30"' in page and 'value="7"' in page and "checked" in page
    assert client.post("/admin/backups/schedule", data={"time": "nope", "keep_days": "7"}).status_code == 422
