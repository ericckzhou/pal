"""Memory cleanup, once a day. The replacement check (memory_replace) catches a newer memory that contradicts an
older one; this catches what piles up around it:

- Suggestions nobody reviewed for `expire_days` are deleted. They were never confirmed, and rejecting one is a
  hard delete anyway.
- Saved memories that no reply has used for `stale_days` are *listed* for review (the Memory page's Unused tab).
  Nothing saved is ever deleted here: the owner keeps one (which restarts its clock) or deletes it.
- Saved memories that say the same thing (vectors almost identical, same kind) become a replacement suggestion,
  so the owner sees them side by side and picks one with the existing Replace / Keep both buttons.

No model is involved. Pinned memories are never listed as unused: the owner pinned them to be sent every time.
"""

import logging
from datetime import date
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from . import memory

log = logging.getLogger("pal.memory_cleanup")

RAN_KEY = "memory_cleanup_last"  # app_settings: the local date of the last run (not an editable setting)
DUPLICATE_SIM = 0.95
DUPLICATE_BATCH = 20

# A memory counts as used when a reply cited it (messages.sources). Its clock starts at the latest of when it
# was saved, confirmed, last kept, or last used.
_LAST_TOUCH = """GREATEST(m.created_at, m.confirmed_at, m.reviewed_at,
                    (SELECT max(x.created_at) FROM messages x
                     WHERE x.sources @> jsonb_build_array(jsonb_build_object('kind', 'memory', 'id', m.id::text))))"""


def expire_suggestions(conn: psycopg.Connection, days: int) -> int:
    if days <= 0:
        return 0
    return conn.execute(
        "DELETE FROM memories WHERE status = 'proposed' AND created_at < now() - make_interval(days => %s)", (days,)
    ).rowcount


def unused(conn: psycopg.Connection, days: int, limit: int = 200) -> list[dict]:
    """Saved, unpinned memories with nothing touching them for `days`, oldest first, with when they were last used."""
    if days <= 0:
        return []
    rows = memory._rows(
        conn,
        f"""SELECT id, last_touch FROM (SELECT m.id, {_LAST_TOUCH} AS last_touch FROM memories m
                WHERE m.status = 'confirmed' AND NOT m.pinned) t
            WHERE last_touch < now() - make_interval(days => %s) ORDER BY last_touch LIMIT %s""",
        (days, limit),
    )
    out = []
    for r in rows:
        item = memory.get(conn, r["id"])
        if item:
            out.append({**item, "last_touch": r["last_touch"]})
    return out


def unused_count(conn: psycopg.Connection, days: int) -> int:
    if days <= 0:
        return 0
    row = conn.execute(
        f"""SELECT count(*) FROM memories m WHERE m.status = 'confirmed' AND NOT m.pinned
            AND {_LAST_TOUCH} < now() - make_interval(days => %s)""",
        (days,),
    ).fetchone()
    return row[0] if row else 0


def keep(conn: psycopg.Connection, memory_id: UUID) -> dict | None:
    """The owner wants this one: it leaves the unused list and its clock restarts."""
    conn.execute("UPDATE memories SET reviewed_at = now() WHERE id = %s AND status = 'confirmed'", (memory_id,))
    return memory.get(conn, memory_id)


def suggest_duplicates(conn: psycopg.Connection, limit: int = DUPLICATE_BATCH) -> int:
    """For each saved memory with a near-identical older one of the same kind, suggest the newer replaces it.

    Skips memories already in a suggestion, and ones the owner has reviewed ("Keep both" marks both reviewed),
    so a dismissed pair isn't suggested again.
    """
    pairs = conn.execute(
        """SELECT n.id, o.id FROM memories n
           CROSS JOIN LATERAL (
               SELECT id, 1 - (embedding <=> n.embedding) AS sim FROM memories
               WHERE status = 'confirmed' AND kind = n.kind AND id <> n.id AND embedding IS NOT NULL
                 AND (created_at, id) < (n.created_at, n.id)
               ORDER BY embedding <=> n.embedding LIMIT 1) o
           WHERE n.status = 'confirmed' AND n.embedding IS NOT NULL AND n.replace_state IS NULL
             AND n.reviewed_at IS NULL AND o.sim >= %s
             AND NOT EXISTS (SELECT 1 FROM memories s WHERE s.replaces_id = o.id AND s.replace_state = 'suggested')
           ORDER BY n.created_at DESC LIMIT %s""",
        (DUPLICATE_SIM, limit),
    ).fetchall()
    made, taken = 0, set()
    for new_id, old_id in pairs:
        if new_id in taken or old_id in taken:  # one pair per memory per run, so suggestions don't chain
            continue
        taken |= {new_id, old_id}
        made += conn.execute(
            """UPDATE memories SET replaces_id = %s, replace_state = 'suggested'
               WHERE id = %s AND replace_state IS NULL""",
            (old_id, new_id),
        ).rowcount
    return made


def daily(conn: psycopg.Connection, expire_days: int, today: date) -> dict | None:
    """Run once per local day. Returns what was done, or None when today's run already happened."""
    last = conn.execute("SELECT value FROM app_settings WHERE key = %s", (RAN_KEY,)).fetchone()
    if last and last[0] == today.isoformat():
        return None
    with conn.transaction():
        conn.execute(
            """INSERT INTO app_settings (key, value) VALUES (%s, %s)
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
            (RAN_KEY, Jsonb(today.isoformat())),
        )
        expired = expire_suggestions(conn, expire_days)
        duplicates = suggest_duplicates(conn)
    return {"expired": expired, "duplicates": duplicates}


def tick(pool, expire_days: int) -> dict | None:
    with pool.connection() as conn:
        return daily(conn, expire_days, date.today())
