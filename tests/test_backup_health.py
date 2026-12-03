from datetime import datetime, timedelta
from pathlib import Path

from pal import backup_health

NOW = datetime(2026, 11, 29, 10, 0).astimezone()  # a Sunday


def notes(db) -> list[str]:
    return [r[0] for r in db.execute("SELECT title FROM notifications ORDER BY fired_at").fetchall()]


def kinds(warnings: list[dict]) -> list[str]:
    return [w["kind"] for w in warnings]


def test_a_failed_backup_warns_and_notifies_once_until_one_succeeds(db):
    backup_health.record(db, ok=False, error="docker: container pal-db-1 is not running", now=NOW)
    backup_health.record(db, ok=False, error="docker: container pal-db-1 is not running", now=NOW + timedelta(days=1))
    assert len(notes(db)) == 1  # the second failure in a row stays quiet
    w = backup_health.warnings(db, NOW - timedelta(hours=2), now=NOW)
    assert kinds(w) == ["backup"] and "not running" in w[0]["message"] and w[0]["level"] == "critical"

    backup_health.record(db, ok=True, now=NOW + timedelta(days=2))
    assert backup_health.warnings(db, NOW + timedelta(days=2), now=NOW + timedelta(days=2)) == []
    backup_health.record(db, ok=False, error="disk full", now=NOW + timedelta(days=3))
    assert len(notes(db)) == 2  # a new failure after a success notifies again


def test_an_old_newest_backup_warns(db):
    assert backup_health.warnings(db, NOW - timedelta(hours=30), now=NOW) == []
    w = backup_health.warnings(db, NOW - timedelta(hours=50), now=NOW)
    assert kinds(w) == ["backup"] and "2 day(s) old" in w[0]["message"]
    assert backup_health.warnings(db, None, now=NOW) == []  # nothing yet on a new install


def test_a_restore_mismatch_warns_until_a_test_passes(db):
    bad = {"ok": False, "tables": {"memories": (10, 9), "tasks": (3, 3)}}
    backup_health.record_verify(db, "pal-20261129-030000.dump.enc", bad, now=NOW)
    w = backup_health.warnings(db, NOW, now=NOW)
    assert kinds(w) == ["backup-verify"] and "memories" in w[0]["message"] and "tasks" not in w[0]["message"]
    assert notes(db) == ["The weekly backup restore test failed. Open Status for details."]

    backup_health.record_verify(db, "x.dump.enc", None, error="pg_restore: invalid archive", now=NOW)
    assert "invalid archive" in backup_health.warnings(db, NOW, now=NOW)[0]["message"]
    backup_health.record_verify(db, "y.dump.enc", {"ok": True, "tables": {"tasks": (3, 3)}}, now=NOW)
    assert backup_health.warnings(db, NOW, now=NOW) == []
    assert backup_health.status(db)["verify"]["ok"] is True


def test_a_backup_is_due_after_the_slot_even_if_pal_was_off_at_three():
    morning = datetime(2026, 11, 29, 9, 0)
    assert backup_health.last_slot(morning) == datetime(2026, 11, 29, 3, 0)
    assert backup_health.last_slot(datetime(2026, 11, 29, 2, 0)) == datetime(2026, 11, 28, 3, 0)
    assert backup_health.is_due(datetime(2026, 11, 28, 3, 1), None, morning)  # PC was off at 03:00 today
    assert not backup_health.is_due(datetime(2026, 11, 29, 3, 0, 5), None, morning)  # done today
    assert backup_health.is_due(None, None, morning)  # never backed up
    assert not backup_health.is_due(None, morning - timedelta(minutes=20), morning)  # failed recently: wait
    assert backup_health.is_due(None, morning - timedelta(hours=2), morning)


def test_run_once_reports_and_tests_the_restore_on_sundays(monkeypatch, tmp_path):
    made = tmp_path / "pal-1.dump.enc"
    monkeypatch.setattr(backup_health.backup_crypto, "load_key", lambda: b"k" * 32)
    monkeypatch.setattr(backup_health.backup, "run_backup", lambda d, k, db, keep: made)
    monkeypatch.setattr(backup_health.backup, "restore_check", lambda p, k, db: {"ok": True, "tables": {}})
    seen: list[tuple] = []
    report = lambda kind, **kw: seen.append((kind, kw))  # noqa: E731

    assert backup_health.run_once(tmp_path, "pal", 14, report, datetime(2026, 11, 29, 3)) == made  # Sunday
    assert seen == [("backup", {"ok": True}), ("verify", {"file": "pal-1.dump.enc", "result": {"ok": True, "tables": {}}})]
    seen.clear()
    backup_health.run_once(tmp_path, "pal", 14, report, datetime(2026, 11, 30, 3))  # Monday: no restore test
    assert seen == [("backup", {"ok": True})]


def test_run_once_reports_a_failure_without_raising(monkeypatch, tmp_path):
    monkeypatch.setattr(backup_health.backup_crypto, "load_key", lambda: b"k" * 32)

    def boom(*a):
        raise RuntimeError("docker exited with 1")

    monkeypatch.setattr(backup_health.backup, "run_backup", boom)
    seen: list[tuple] = []
    assert backup_health.run_once(Path(tmp_path), "pal", 14, lambda kind, **kw: seen.append((kind, kw)),
                                  datetime(2026, 11, 29, 3)) is None
    assert seen == [("backup", {"ok": False, "error": "docker exited with 1"})]


def test_status_shows_backup_warnings(authed, db):
    backup_health.record(db, ok=False, error="container stopped")
    body = authed.get("/api/status").json()
    assert "backup" in [w["kind"] for w in body["pressure"]]
    assert body["pressure"][0]["level"] == "critical"
    assert body["backups"]["health"]["last"]["ok"] is False
