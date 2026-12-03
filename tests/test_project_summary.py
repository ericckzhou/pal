import json
from datetime import date

from pal import project_summary, work
from pal.llm import LLMError

TODAY = date(2026, 12, 3)
DRAFT = "Kitchen remodel. Quotes are in and the countertop is next; the budget draft is in progress."


def busy_project(db, name="Kitchen"):
    p = work.create_project(db, name, "Redo the kitchen.")
    db.execute("UPDATE projects SET summary_set_at = now() - interval '2 days' WHERE id = %s", (p["id"],))
    work.create_task(db, "Pick countertop", p["id"])
    return p


def test_a_project_with_new_activity_gets_a_draft_that_never_replaces_the_summary(db, llm):
    p = busy_project(db)
    work.create_project(db, "Quiet")  # nothing in it: no draft
    llm.json_reply = json.dumps({"summary": DRAFT})

    assert project_summary.due(db) == [p["id"]]
    assert project_summary.daily(db, llm, TODAY) == 1
    got = work.get_project(db, p["id"])
    assert (got["summary"], got["summary_suggestion"]) == ("Redo the kitchen.", DRAFT)
    sent = json.loads(llm.json_calls[-1][1]["content"])
    assert sent["name"] == "Kitchen" and sent["open_tasks"][0]["title"] == "Pick countertop"
    assert project_summary.due(db) == []  # a draft is waiting
    assert project_summary.daily(db, llm, TODAY) is None  # once a day


def test_accept_edit_and_dismiss(authed, db, llm):
    p = busy_project(db)
    llm.json_reply = json.dumps({"summary": DRAFT})
    project_summary.daily(db, llm, TODAY)

    r = authed.post(f"/api/projects/{p['id']}/summary-suggestion/accept", json={"text": "My own words about it."})
    assert r.status_code == 200
    assert (r.json()["summary"], r.json()["summary_suggestion"]) == ("My own words about it.", None)
    assert project_summary.due(db) == []  # just written: nothing newer
    assert authed.post(f"/api/projects/{p['id']}/summary-suggestion/accept", json={}).status_code == 404

    work.create_task(db, "Order tiles", p["id"])
    project_summary.daily(db, llm, date(2026, 12, 4))
    r = authed.post(f"/api/projects/{p['id']}/summary-suggestion/dismiss")
    assert r.status_code == 200 and r.json()["summary"] == "My own words about it."
    assert project_summary.due(db) == []  # dismissed: wait for newer activity


def test_unusable_or_unchanged_drafts_are_dropped(db, llm):
    p = busy_project(db)
    llm.json_reply = json.dumps({"summary": "ok"})  # too short
    assert project_summary.draft(db, llm, p["id"]) is None
    llm.json_reply = json.dumps({"summary": "Redo the kitchen."})  # same as now
    assert project_summary.draft(db, llm, p["id"]) is None
    llm.json_reply = "not json"
    assert project_summary.draft(db, llm, p["id"]) is None
    assert work.get_project(db, p["id"])["summary_suggestion"] is None


def test_a_model_outage_retries_on_the_next_tick(db, llm):
    busy_project(db)

    def down(*a):
        raise LLMError("could not reach Ollama")

    llm.complete_json = down
    assert project_summary.daily(db, llm, TODAY) == 0
    llm.complete_json = lambda *a: json.dumps({"summary": DRAFT})
    assert project_summary.daily(db, llm, TODAY) == 1  # not marked as run while the model was down


def test_editing_the_summary_by_hand_counts_as_seen(authed, db):
    p = busy_project(db)
    authed.patch(f"/api/projects/{p['id']}", json={"summary": "Fresh"})
    assert project_summary.due(db) == []


def test_archived_projects_are_left_alone(db):
    p = busy_project(db)
    work.update_project(db, p["id"], status="archived")
    assert project_summary.due(db) == []
