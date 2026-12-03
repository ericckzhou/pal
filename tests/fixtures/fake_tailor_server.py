"""A stand-in for Tailor's tailor-mcp (stdio), with the same tool names, inputs and result shapes.

  --apps PATH     a JSON list of applications to return (default: none)
  --record PATH   append each suggest_status call to this file as a JSON line
  --off           every tool refuses as Tailor does while "Let pal suggest statuses" is off
  --no-suggest    leave out the suggest_status tool (an old Tailor)
  --outcome X     what suggest_status answers (default: created)
  --no-dates      suggest_status takes no event_date / event_time (a Tailor before dated suggestions)
"""

import argparse
import json
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP

p = argparse.ArgumentParser()
p.add_argument("--apps")
p.add_argument("--record")
p.add_argument("--off", action="store_true")
p.add_argument("--no-suggest", action="store_true")
p.add_argument("--outcome", default="created")
p.add_argument("--no-dates", action="store_true")
opts = p.parse_args()

server = FastMCP("tailor")


def _check() -> None:
    if opts.off:
        raise PermissionError('Tailor isn\'t letting pal in: turn on "Let pal suggest statuses" on Tailor\'s Settings tab')


@server.tool()
def list_applications(since: str | None = None) -> dict:
    """Applications."""
    _check()
    apps = json.loads(Path(opts.apps).read_text(encoding="utf-8")) if opts.apps else []
    return {"applications": [a for a in apps if since is None or a["date"] >= since]}


def _suggest(application_id: str, call: dict) -> dict:
    _check()
    if application_id == "gone":
        raise LookupError("no application 'gone'; call list_applications for the ids")
    if opts.record:
        with open(opts.record, "a", encoding="utf-8") as f:
            f.write(json.dumps({"application_id": application_id, **call}) + "\n")
    return {"outcome": opts.outcome}


if not opts.no_suggest and opts.no_dates:

    @server.tool()
    def suggest_status(
        application_id: str,
        status: Literal["assessment", "interviewing", "offer", "rejected"],
        reason: str,
        message_id: str,
        email_date: str,
    ) -> dict:
        """Suggest."""
        return _suggest(application_id, {"status": status, "reason": reason, "message_id": message_id,
                                         "email_date": email_date})

elif not opts.no_suggest:

    @server.tool()
    def suggest_status(  # noqa: F811 - one or the other is defined
        application_id: str,
        status: Literal["assessment", "interviewing", "offer", "rejected"],
        reason: str,
        message_id: str,
        email_date: str,
        event_date: str | None = None,
        event_time: str | None = None,
    ) -> dict:
        """Suggest."""
        call = {"status": status, "reason": reason, "message_id": message_id, "email_date": email_date}
        if event_date is not None:
            call.update(event_date=event_date, event_time=event_time)
        return _suggest(application_id, call)


server.run("stdio")
