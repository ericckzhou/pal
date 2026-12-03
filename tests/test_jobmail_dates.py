"""Dates in replies to job applications: the interview day or an assessment's or offer's deadline goes to Tailor with
the suggestion (it becomes a milestone there once accepted) and becomes one of pal's own reminders.

The model only copies the words; code checks they're in the email and works out the date (pal.when)."""

from datetime import date, datetime

import pytest

from pal import jobmail, reminders, tailor, when
from pal.connectors import store
from pal.connectors import tailor as tailor_mcp

from .test_gmail import FakeGmail, client_for, message
from .test_tailor import FOLDER, NOW, ScriptedLLM, params, recorded

SENT = datetime(2026, 11, 30, 9, 12)  # a Monday


def msg(body: str, subject: str = "Next steps") -> dict:
    return {"from": "talent@verkada.com", "subject": subject, "body": body, "date": ""}


# ── finding the day ──────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("phrase", "body", "status", "expected"), [
    ("Thursday, December 3 at 2:00 PM", "Your interview is on Thursday, December 3 at 2:00 PM.", "interviewing",
     (date(2026, 12, 3), "14:00")),
    ("tomorrow at 10am", "Can you do tomorrow at 10am?", "interviewing", (date(2026, 12, 1), "10:00")),
    ("Friday", "Please finish the assessment by Friday.", "assessment", (date(2026, 12, 4), None)),
    ("within 5 days", "Complete the test within 5 days of this email.", "assessment", (date(2026, 12, 5), None)),
    ("by December 10", "Let us know by December 10.", "offer", (date(2026, 12, 10), None)),
    ("12/15", "The deadline is 12/15.", "offer", (date(2026, 12, 15), None)),
])
def test_the_day_the_email_gives(phrase, body, status, expected):
    found = jobmail.event_when(phrase, msg(body), status, SENT)
    assert found is not None
    assert (found.day, found.time) == expected


@pytest.mark.parametrize(("phrase", "body", "status"), [
    ("", "Your interview is on Thursday.", "interviewing"),  # the model gave none
    ("Wednesday at 3pm", "Your interview is on Thursday.", "interviewing"),  # not what the email says
    ("at 2pm", "Your interview is at 2pm.", "interviewing"),  # a time without its day
    ("next week", "We'd like to talk next week.", "interviewing"),  # not one day
    ("in April", "Our next cohort starts in April.", "offer"),
    ("Thursday", "Unfortunately, on Thursday we decided not to move forward.", "rejected"),  # a rejection has no date
    ("Thursday", "Your interview is on Thursday.", "received"),
    ("2027-06-01", "Your interview is on 2027-06-01.", "interviewing"),  # more than EVENT_WITHIN_DAYS ahead
    ("2026-11-01", "Your interview was on 2026-11-01.", "interviewing"),  # before the email
])
def test_no_day_unless_the_email_names_one_ahead(phrase, body, status):
    assert jobmail.event_when(phrase, msg(body), status, SENT) is None


def test_the_phrase_may_differ_in_case_and_spacing():
    found = jobmail.event_when("thursday,  december 3", msg("Interview: Thursday,\nDecember 3."), "interviewing", SENT)
    assert found is not None and found.day == date(2026, 12, 3)


def test_names_day():
    assert when.names_day("Thursday at 2pm") and when.names_day("Dec 3") and when.names_day("tomorrow")
    assert not when.names_day("at 2pm") and not when.names_day("next week") and not when.names_day("in April")


# ── the reminder ─────────────────────────────────────────────────────────────────────────────────────────────────


def test_an_interview_is_reminded_that_morning():
    at, title = jobmail.reminder_for("interviewing", "Verkada", jobmail.Event(date(2026, 12, 3), "14:00"))
    assert at == datetime(2026, 12, 3, 8, 0) and title == "Interview with Verkada today at 14:00"


def test_an_early_interview_is_reminded_an_hour_before():
    at, _ = jobmail.reminder_for("interviewing", "Verkada", jobmail.Event(date(2026, 12, 3), "08:15"))
    assert at == datetime(2026, 12, 3, 7, 15)


def test_a_deadline_is_reminded_the_day_before():
    at, title = jobmail.reminder_for("assessment", "Acme", jobmail.Event(date(2026, 12, 4), None))
    assert at == datetime(2026, 12, 3, 9, 0) and title == "Acme's online assessment is due tomorrow"
    at, title = jobmail.reminder_for("offer", "Acme", jobmail.Event(date(2026, 12, 4), "17:00"))
    assert at == datetime(2026, 12, 3, 9, 0) and title == "Reply to Acme's offer by tomorrow at 17:00"


# ── a whole scan ─────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def ready(db, tmp_path, monkeypatch):
    tailor.save(db, FOLDER)
    store.create(db, "google", "gmail", "owner@example.com", ["gmail.readonly"])
    monkeypatch.setattr(tailor_mcp, "server_params", lambda folder: params(tmp_path))
    return tmp_path


INVITE = message("bbbb0001", "Verkada: interview", "Your phone screen is on Thursday, December 3 at 2:00 PM.",
                 sender="Recruiting <talent@verkada.com>")
LABEL = {"application": 1, "status": "interviewing", "reason": "Phone screen booked.",
         "when": "Thursday, December 3 at 2:00 PM"}


def _reminders(db) -> list[tuple[str, datetime]]:
    return [(r["title"], reminders.to_local(r["due_at"])) for r in reminders.list_reminders(db)]


def test_a_scan_sends_the_date_and_sets_a_reminder(db, ready):
    out = jobmail.scan(db, ScriptedLLM(LABEL), client_for(FakeGmail([INVITE])), now=NOW)
    assert out == {"status": "ok", "read": 1, "matched": 1, "suggested": 1, "reminders": 1}
    [sent] = recorded(ready)
    assert (sent["event_date"], sent["event_time"]) == ("2026-12-03", "14:00")
    assert _reminders(db) == [("Interview with Verkada Inc. today at 14:00", datetime(2026, 12, 3, 8, 0))]
    assert "1 reminder" in db.execute("SELECT title FROM notifications").fetchone()[0]


def test_the_same_interview_in_two_emails_is_reminded_once(db, ready):
    second = message("bbbb0002", "Re: Verkada: interview", "Confirming Thursday, December 3 at 2:00 PM.",
                     sender="Recruiting <talent@verkada.com>")
    jobmail.scan(db, ScriptedLLM(LABEL, LABEL), client_for(FakeGmail([INVITE, second])), now=NOW)
    assert len(_reminders(db)) == 1


def test_no_reminder_when_tailor_kept_nothing(db, ready, monkeypatch):
    monkeypatch.setattr(tailor_mcp, "server_params", lambda folder: params(ready, "--outcome", "not_forward"))
    out = jobmail.scan(db, ScriptedLLM(LABEL), client_for(FakeGmail([INVITE])), now=NOW)
    assert out["suggested"] == 0 and out["reminders"] == 0 and _reminders(db) == []


def test_no_reminder_once_its_time_has_passed(db, ready):
    late = datetime(2026, 12, 3, 9, 0)
    out = jobmail.scan(db, ScriptedLLM(LABEL), client_for(FakeGmail([INVITE])), now=late)
    assert out["reminders"] == 0 and recorded(ready)[0]["event_date"] == "2026-12-03"


def test_an_older_tailor_gets_the_suggestion_without_the_date(db, ready, monkeypatch):
    monkeypatch.setattr(tailor_mcp, "server_params", lambda folder: params(ready, "--no-dates"))
    out = jobmail.scan(db, ScriptedLLM(LABEL), client_for(FakeGmail([INVITE])), now=NOW)
    assert out["suggested"] == 1 and out["reminders"] == 1
    assert "event_date" not in recorded(ready)[0]


def test_a_made_up_date_goes_nowhere(db, ready):
    made_up = {**LABEL, "when": "Friday at 9am"}
    jobmail.scan(db, ScriptedLLM(made_up), client_for(FakeGmail([INVITE])), now=NOW)
    assert recorded(ready)[0].get("event_date") is None and _reminders(db) == []
