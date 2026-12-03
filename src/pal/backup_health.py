"""Backup health: the nightly backup records how it went, a missed night is caught up, and once a week the new
backup is restored into a scratch database to prove it can be read back.

The backup thread has no database of its own, so it reports through `record`/`record_verify`, which keep the
outcome in app_settings. Status turns that into warnings, and a failure sends one notification, not one a night.
"""

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from . import backup, backup_crypto

log = logging.getLogger("pal.backup_health")

LAST_KEY = "backup_last"  # app_settings: {"ok", "at", "error", "notified"}
VERIFY_KEY = "backup_verify_last"  # app_settings: {"ok", "at", "file", "mismatched", "error", "notified"}
BACKUP_HOUR = 3
VERIFY_WEEKDAY = 6  # Sunday
STALE_AFTER = timedelta(hours=36)  # a skipped night plus slack, so one late run doesn't warn
RETRY_AFTER = timedelta(hours=1)
CHECK_EVERY_S = 600


def _get(conn: psycopg.Connection, key: str) -> dict | None:
    row = conn.execute("SELECT value FROM app_settings WHERE key = %s", (key,)).fetchone()
    return row[0] if row and isinstance(row[0], dict) else None


def _put(conn: psycopg.Connection, key: str, value: dict) -> None:
    conn.execute(
        """INSERT INTO app_settings (key, value) VALUES (%s, %s)
           ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
        (key, Jsonb(value)),
    )


def _short(error: str | None) -> str | None:
    return " ".join(error.split())[:300] if error else None


def _store(conn: psycopg.Connection, key: str, state: dict, title: str) -> dict:
    """Save a result. The first failure after a success sends a notification; later failures in a row don't."""
    prev = _get(conn, key) or {}
    notify = not state["ok"] and not (prev.get("ok") is False and prev.get("notified"))
    state = {**state, "notified": (not state["ok"]) and (notify or bool(prev.get("notified")))}
    with conn.transaction():
        _put(conn, key, state)
        if notify:
            conn.execute("INSERT INTO notifications (title) VALUES (%s)", (title,))
    return state


def record(conn: psycopg.Connection, ok: bool, error: str | None = None, now: datetime | None = None) -> dict:
    now = now or datetime.now().astimezone()
    return _store(conn, LAST_KEY, {"ok": ok, "at": now.isoformat(), "error": _short(error)},
                  "pal's database backup failed. Open Status for the reason.")


def record_verify(conn: psycopg.Connection, file: str, report: dict | None, error: str | None = None,
                  now: datetime | None = None) -> dict:
    """`report` is backup.restore_check's result; None with `error` when the restore itself failed."""
    now = now or datetime.now().astimezone()
    mismatched = sorted(t for t, (a, b) in (report or {}).get("tables", {}).items() if a != b)
    ok = report is not None and report["ok"] and error is None
    return _store(conn, VERIFY_KEY,
                  {"ok": ok, "at": now.isoformat(), "file": file, "mismatched": mismatched[:20], "error": _short(error)},
                  "The weekly backup restore test failed. Open Status for details.")


def warnings(conn: psycopg.Connection, latest_at: datetime | None, now: datetime | None = None) -> list[dict]:
    """Status warnings for backups. (Unencrypted backups are shown on the Backups tile.)"""
    now = now or datetime.now().astimezone()
    out = []
    last = _get(conn, LAST_KEY)
    if last and not last["ok"]:
        out.append({"level": "critical", "kind": "backup",
                    "message": f"The last backup failed: {last.get('error') or 'unknown error'}. "
                               "Check that the database container is running, then run `pal backup`."})
    elif latest_at is not None and now - latest_at > STALE_AFTER:
        out.append({"level": "critical", "kind": "backup",
                    "message": f"The newest backup is {(now - latest_at).days or 1} day(s) old. "
                               "Is pal's background work running?"})
    verify = _get(conn, VERIFY_KEY)
    if verify and not verify["ok"]:
        detail = verify.get("error") or ("row counts differ in " + ", ".join(verify.get("mismatched") or []))
        out.append({"level": "critical", "kind": "backup-verify",
                    "message": f"The weekly restore test of {verify.get('file')} failed ({detail}). "
                               "Run `pal backup --check` to try again."})
    return out


def status(conn: psycopg.Connection) -> dict:
    return {"last": _get(conn, LAST_KEY), "verify": _get(conn, VERIFY_KEY)}


# ---------- the backup thread ----------

def last_slot(now: datetime, hour: int = BACKUP_HOUR) -> datetime:
    """The most recent time a backup was due: today at `hour`, or yesterday if that's still ahead."""
    slot = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=1)


def is_due(newest: datetime | None, last_try: datetime | None, now: datetime) -> bool:
    """Due when the newest backup predates the last slot (PC off at 03:00 included), and not retried too soon."""
    if newest is not None and newest >= last_slot(now):
        return False
    return last_try is None or now - last_try >= RETRY_AFTER


def newest_backup(backup_dir: Path) -> datetime | None:
    files = backup.backup_files(backup_dir)
    return datetime.fromtimestamp(files[-1].stat().st_mtime) if files else None


def run_once(backup_dir: Path, db_name: str, keep: int, report: Callable[..., None], now: datetime) -> Path | None:
    """One backup, plus the restore test on Sundays. Outcomes go to `report(kind, **kw)`."""
    try:
        key = backup_crypto.load_key()
        path = backup.run_backup(backup_dir, key, db_name, keep)
    except Exception as exc:
        log.exception("backup failed")
        report("backup", ok=False, error=str(exc) or type(exc).__name__)
        return None
    log.info("backup written: %s", path)
    report("backup", ok=True)
    if now.weekday() == VERIFY_WEEKDAY:
        try:
            result = backup.restore_check(path, key, db_name)
            report("verify", file=path.name, result=result)
        except Exception as exc:
            log.exception("backup restore test failed")
            report("verify", file=path.name, result=None, error=str(exc) or type(exc).__name__)
    return path


def start(backup_dir: Path, db_name: str, keep: int, pool) -> threading.Thread:
    """Check every 10 minutes whether a backup is due. The key is read each run, so a key restored later is used."""
    def report(kind: str, **kw) -> None:
        try:
            with pool.connection() as conn:
                if kind == "backup":
                    record(conn, kw["ok"], kw.get("error"))
                else:
                    record_verify(conn, kw["file"], kw["result"], kw.get("error"))
        except Exception:
            log.exception("could not record the backup outcome")

    def loop() -> None:
        last_try: datetime | None = None
        while True:
            now = datetime.now()
            try:
                if is_due(newest_backup(backup_dir), last_try, now):
                    last_try = now
                    run_once(backup_dir, db_name, keep, report, now)
            except Exception:
                log.exception("backup check failed")
            threading.Event().wait(CHECK_EVERY_S)

    thread = threading.Thread(target=loop, name="pal-nightly-backup", daemon=True)
    thread.start()
    return thread
