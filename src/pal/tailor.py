"""The Tailor connection: where Tailor is on this PC, whether pal may use it, and what the Connections page shows.

The scan itself is in jobmail.py. This module keeps the `connections` row (provider 'tailor', service
'applications'; config holds the folder only) and runs the page's Test. Native Windows only, like StarcallOS:
Tailor's Python lives on the PC, not in pal's Docker image.
"""

import re

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import db, mail
from .config import in_container
from .connectors import tailor as tailor_mcp

PROVIDER, SERVICE = "tailor", "applications"
DOCKER_REASON = "Docker build: Tailor runs on native Windows only"
ERROR_MAX = 500


class SetupError(ValueError):
    pass


def connection(conn: psycopg.Connection) -> dict | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            "SELECT id, enabled, config, cursor, last_sync_at, last_ok_at, last_error FROM connections "
            "WHERE provider = %s AND service = %s",
            (PROVIDER, SERVICE),
        ).fetchone()


def folder_of(row: dict | None) -> str | None:
    folder = ((row or {}).get("config") or {}).get("folder")
    return folder if isinstance(folder, str) and folder else None


def clean_folder(raw: str) -> str:
    """The Tailor folder as saved. Takes Explorer's "Copy as path" quotes, and Tailor's backend folder, which it
    shortens to the Tailor folder. Test checks that tailor-mcp is there."""
    path = raw.strip().strip('"').strip().rstrip("\\/")
    if not path:
        raise SetupError("Enter the path to your Tailor folder.")
    if not (re.match(r"^[A-Za-z]:[\\/]", path) or path.startswith(("\\\\", "/"))):
        raise SetupError(r"Use the full path, starting with the drive (C:\...).")
    parts = re.split(r"[\\/]+", path)
    if len(parts) > 1 and parts[-1].lower() == "backend":
        sep = "/" if "/" in path and "\\" not in path else "\\"
        path = sep.join(parts[:-1])
    if len(path) > tailor_mcp.FOLDER_MAX:
        raise SetupError("That path is too long.")
    return path


def save(conn: psycopg.Connection, folder: str) -> dict:
    """Add the Tailor connection, or change its folder. A new folder clears the old outcome until a Test."""
    config = {"folder": clean_folder(folder)}
    conn.execute(
        "INSERT INTO connections (provider, service, config) VALUES (%s, %s, %s) "
        "ON CONFLICT (provider, service) DO UPDATE SET config = EXCLUDED.config, "
        "last_error = CASE WHEN connections.config = EXCLUDED.config THEN connections.last_error END, "
        "last_ok_at = CASE WHEN connections.config = EXCLUDED.config THEN connections.last_ok_at END",
        (PROVIDER, SERVICE, Jsonb(config)),
    )
    return db.require(connection(conn), "connection")


def set_enabled(conn: psycopg.Connection, enabled: bool) -> bool:
    return conn.execute("UPDATE connections SET enabled = %s WHERE provider = %s AND service = %s",
                        (enabled, PROVIDER, SERVICE)).rowcount == 1


def remove(conn: psycopg.Connection) -> bool:
    """Forget the connection and which emails were already read for it. Suggestions already in Tailor stay there."""
    conn.execute("DELETE FROM jobmail_seen")
    return conn.execute("DELETE FROM connections WHERE provider = %s AND service = %s",
                        (PROVIDER, SERVICE)).rowcount == 1


def record_ok(conn: psycopg.Connection) -> None:
    conn.execute("UPDATE connections SET last_ok_at = now(), last_error = NULL WHERE provider = %s AND service = %s",
                 (PROVIDER, SERVICE))


def record_error(conn: psycopg.Connection, err: BaseException) -> None:
    text = f"{err.kind}: {err.message}" if isinstance(err, tailor_mcp.TailorError) else f"{type(err).__name__}: {err}"
    conn.execute("UPDATE connections SET last_error = %s WHERE provider = %s AND service = %s",
                 (text[:ERROR_MAX], PROVIDER, SERVICE))


def params_for(row: dict | None):
    """How to start tailor-mcp for the saved folder (raises TailorError when the folder isn't a Tailor install)."""
    folder = folder_of(row)
    if folder is None:
        raise SetupError("Save the Tailor folder first.")
    return tailor_mcp.server_params(folder)


def test(conn: psycopg.Connection) -> dict:
    """Start tailor-mcp, read the application list once, and record how it went on the row."""
    if in_container():
        raise SetupError(f"It won't run here: {DOCKER_REASON}.")
    row = connection(conn)
    try:
        params = params_for(row)

        async def count(session: tailor_mcp.Session) -> int:
            return len(await session.list_applications())

        n = tailor_mcp.run(params, count)
    except tailor_mcp.TailorError as exc:
        record_error(conn, exc)
        return {"ok": False, "error": {"kind": exc.kind, "message": exc.message}}
    record_ok(conn)
    return {"ok": True, "applications": n}


def public(conn: psycopg.Connection, sync_minutes: int) -> dict:
    """The Tailor card. Only the owner's own settings and outcomes; nothing from Tailor or the mail is kept."""
    row = connection(conn)
    out: dict = {
        "native": not in_container(),
        "reason": DOCKER_REASON if in_container() else None,
        "gmail": mail.connected(conn),
        "every_minutes": sync_minutes,
        "connection": None,
    }
    if row is not None:
        out["connection"] = {
            "id": str(row["id"]), "enabled": row["enabled"], "folder": folder_of(row) or "",
            "last_ok_at": row["last_ok_at"], "last_scan_at": row["last_sync_at"], "last_error": row["last_error"],
            "emails_read": db.scalar(conn, "SELECT count(*) FROM jobmail_seen"),
            "suggested": db.scalar(conn, "SELECT count(*) FROM jobmail_seen WHERE outcome = 'created'"),
        }
    return out
