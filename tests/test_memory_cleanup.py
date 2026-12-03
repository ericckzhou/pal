from datetime import date

from psycopg.types.json import Jsonb

from pal import embed, memory, memory_cleanup

TODAY = date(2026, 12, 3)


def saved(db, text, **kw):
    return memory.create(db, text, origin="stated", status="confirmed", **kw)


def age(db, memory_id, days: int) -> None:
    db.execute(
        "UPDATE memories SET created_at = now() - make_interval(days => %s), confirmed_at = now() - make_interval(days => %s) "
        "WHERE id = %s",
        (days, days, memory_id),
    )


def cite(db, memory_id, days_ago: int) -> None:
    """A reply `days_ago` days old that used the memory."""
    conv = db.execute("INSERT INTO conversations (title) VALUES ('x') RETURNING id").fetchone()[0]
    db.execute(
        "INSERT INTO messages (conversation_id, role, content, sources, created_at) "
        "VALUES (%s, 'assistant', 'ok', %s, now() - make_interval(days => %s))",
        (conv, Jsonb([{"kind": "memory", "id": str(memory_id), "handle": "m1"}]), days_ago),
    )


def test_old_unreviewed_suggestions_expire_and_saved_ones_never_do(db):
    old = memory.create(db, "Owner likes tea", origin="inferred", status="proposed")
    fresh = memory.create(db, "Owner likes coffee", origin="inferred", status="proposed")
    keep = saved(db, "Owner lives in Leeds")
    for m in (old, keep):
        age(db, m["id"], 45)
    assert memory_cleanup.expire_suggestions(db, 30) == 1
    assert memory.get(db, old["id"]) is None
    assert memory.get(db, fresh["id"]) and memory.get(db, keep["id"])
    assert memory_cleanup.expire_suggestions(db, 0) == 0  # 0 = never


def test_unused_lists_old_uncited_unpinned_memories_and_keep_restarts_the_clock(authed, db):
    idle = saved(db, "Owner's old bike is blue")
    used = saved(db, "Owner's sister is Ana")
    pinned = saved(db, "Owner is vegetarian", pinned=True)
    new = saved(db, "Owner started piano")
    for m in (idle, used, pinned):
        age(db, m["id"], 400)
    cite(db, used["id"], 10)

    listed = authed.get("/api/memories/unused").json()
    assert [m["text"] for m in listed] == ["Owner's old bike is blue"] and listed[0]["last_touch"]
    assert memory_cleanup.unused_count(db, 180) == 1
    assert new["id"] not in [m["id"] for m in listed]

    assert authed.post(f"/api/memories/{idle['id']}/keep").status_code == 200
    assert authed.get("/api/memories/unused").json() == []
    assert memory.get(db, idle["id"])["status"] == "confirmed"  # kept, never deleted
    assert memory_cleanup.unused(db, 0) == []  # 0 = off


def test_near_identical_saved_memories_become_one_replace_suggestion(db, llm):
    a = saved(db, "Owner's dentist is Dr Patel")
    saved(db, "Owner likes long walks")
    b = saved(db, "Owner's dentist is Dr Patel.")
    embed.embed_pending(db, llm)
    assert memory_cleanup.suggest_duplicates(db) == 1
    newer = memory.get(db, b["id"])
    assert (newer["replace_state"], newer["replaces_id"]) == ("suggested", a["id"])
    assert memory_cleanup.suggest_duplicates(db) == 0  # already suggested


def test_keep_both_stops_the_pair_being_suggested_again(authed, db, llm):
    a = saved(db, "Owner's gym is Fitzone")
    b = saved(db, "Owner's gym is Fitzone!")
    embed.embed_pending(db, llm)
    memory_cleanup.suggest_duplicates(db)
    assert authed.post(f"/api/memories/{b['id']}/keep-both").status_code == 200
    assert memory_cleanup.suggest_duplicates(db) == 0
    assert memory.get(db, a["id"])["status"] == memory.get(db, b["id"])["status"] == "confirmed"


def test_different_kinds_are_not_duplicates(db, llm):
    saved(db, "Dentist Dr Patel", kind="person")
    saved(db, "Dentist Dr Patel", kind="fact")
    embed.embed_pending(db, llm)
    assert memory_cleanup.suggest_duplicates(db) == 0


def test_daily_runs_once_per_day(db):
    old = memory.create(db, "Owner likes tea", origin="inferred", status="proposed")
    age(db, old["id"], 45)
    assert memory_cleanup.daily(db, 30, TODAY) == {"expired": 1, "duplicates": 0}
    assert memory_cleanup.daily(db, 30, TODAY) is None
    assert memory_cleanup.daily(db, 30, date(2026, 12, 4)) == {"expired": 0, "duplicates": 0}
