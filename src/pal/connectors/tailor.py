"""Tailor, the owner's job-application tracker, over a short MCP stdio session.

pal starts Tailor's `tailor-mcp` server (`<tailor>/backend/.venv/.../python -m app.palbridge`) as a child process,
uses it, and closes it again. A session lasts one mail scan or one Test, so unlike StarcallOS (searched during chat
turns, where a cold start would show) nothing stays running between scans. Tailor doesn't need to be open: the
server reads and writes Tailor's SQLite database itself.

What pal may do there is decided by Tailor, not pal: two tools, `list_applications` (company, role, date, status,
job link) and `suggest_status` (a pending suggestion the owner accepts or dismisses in Tailor). Both refuse while
Tailor's "Let pal suggest statuses" switch is off (`TailorError("off")`).

Trust: like StarcallOS, Tailor is trusted local code at a folder the owner chose, running as the same Windows user
with no sandbox. The environment allowlist only keeps pal's own secrets out of its environment.
"""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO, cast

import anyio
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from .starcall import _last_line, _stderr_tail, child_env

START_TIMEOUT = 20.0  # seconds for Python to start Tailor's server and list its tools
CALL_TIMEOUT = 15.0
FOLDER_MAX = 400
REQUIRED_TOOLS = {
    "list_applications": ("since",),
    "suggest_status": ("application_id", "status", "reason", "message_id", "email_date"),
}
STATUSES = ("assessment", "interviewing", "offer", "rejected")
DATE_INPUTS = ("event_date", "event_time")  # newer Tailors take the date an email gives; older ones don't
_OFF = re.compile(r"isn't letting pal in|Let pal suggest statuses", re.I)
_PYTHONS = (("backend", ".venv", "Scripts", "python.exe"), ("backend", ".venv", "bin", "python"))


class TailorError(Exception):
    """A Tailor failure with a stable `kind`: folder_missing, python_missing, start_failed, incompatible_server,
    off, timeout, tool_error."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class Application:
    id: str
    company: str
    role: str
    date: str
    status: str
    job_url: str | None = None


def find_python(folder: str) -> Path:
    """Tailor's own Python, inside the folder the owner gave (the Tailor checkout)."""
    root = Path(folder)
    for parts in _PYTHONS:
        candidate = root.joinpath(*parts)
        if candidate.is_file():
            return candidate
    raise TailorError(
        "python_missing",
        f"No Tailor install in {folder}: backend\\.venv wasn't found. Set Tailor up there first (its README), "
        "then press Test.",
    )


def server_params(folder: str) -> StdioServerParameters:
    root = Path(folder)
    if not (root / "backend" / "app" / "palbridge").is_dir():
        raise TailorError(
            "folder_missing",
            f"{folder} isn't a Tailor folder with tailor-mcp in it (backend\\app\\palbridge). Update Tailor, or point "
            "pal at the folder that holds Tailor's backend and frontend folders.",
        )
    python = find_python(folder)
    return StdioServerParameters(
        command=str(python), args=["-m", "app.palbridge"], env=child_env(), cwd=str(root / "backend")
    )


def _takes_dates(listed: types.ListToolsResult) -> bool:
    tool = next((t for t in listed.tools if t.name == "suggest_status"), None)
    props = ((tool.inputSchema or {}).get("properties") or {}) if tool is not None else {}
    return all(k in props for k in DATE_INPUTS)


def _check_contract(listed: types.ListToolsResult) -> None:
    tools = {t.name: t for t in listed.tools}
    for name, inputs in REQUIRED_TOOLS.items():
        tool = tools.get(name)
        if tool is None:
            raise TailorError("incompatible_server", f"This Tailor has no {name} tool; update Tailor.")
        props = (tool.inputSchema or {}).get("properties") or {}
        missing = [k for k in inputs if k not in props]
        if missing:
            raise TailorError("incompatible_server", f"Tailor's {name} takes no {', '.join(missing)}; update Tailor.")


def _result(name: str, result: types.CallToolResult) -> dict:
    text = next((c.text for c in result.content if isinstance(c, types.TextContent)), "")
    if result.isError:
        if _OFF.search(text):
            raise TailorError("off", "Tailor isn't letting pal in: tick \"Let pal suggest statuses\" on Tailor's "
                                     "Settings tab.")
        raise TailorError("tool_error", f"Tailor returned an error: {text[:300]}")
    data: Any = result.structuredContent
    if data is None or (isinstance(data, dict) and set(data) == {"result"}):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
    if not isinstance(data, dict):
        raise TailorError("incompatible_server", f"Tailor's {name} returned something pal can't read; update Tailor.")
    return data


def parse_applications(data: dict) -> list[Application]:
    out = []
    for item in data.get("applications") or []:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        out.append(Application(
            id=item["id"], company=str(item.get("company") or ""), role=str(item.get("role") or ""),
            date=str(item.get("date") or ""), status=str(item.get("status") or ""),
            job_url=item.get("job_url") if isinstance(item.get("job_url"), str) else None,
        ))
    return out


class Session:
    """One open tailor-mcp session. Methods are async; `run` below drives a whole session from a sync caller."""

    def __init__(self, session: ClientSession, call_timeout: float, takes_dates: bool = False) -> None:
        self._session = session
        self._timeout = call_timeout
        self.takes_dates = takes_dates  # whether this Tailor keeps the date an email gives

    async def _call(self, name: str, args: dict) -> dict:
        try:
            with anyio.fail_after(self._timeout):
                result = await self._session.call_tool(name, args)
        except TimeoutError:
            raise TailorError("timeout", f"Tailor took longer than {self._timeout:g} s to answer.") from None
        return _result(name, result)

    async def list_applications(self, since: str | None = None) -> list[Application]:
        return parse_applications(await self._call("list_applications", {"since": since} if since else {}))

    async def suggest_status(self, application_id: str, status: str, reason: str, message_id: str,
                             email_date: str, event_date: str | None = None, event_time: str | None = None) -> str:
        """`event_date` (YYYY-MM-DD) and `event_time` (HH:MM): the day the email gives for the step. Left out for a
        Tailor that doesn't take them."""
        if status not in STATUSES:
            raise ValueError(f"status must be one of {', '.join(STATUSES)}")
        args = {"application_id": application_id, "status": status, "reason": reason[:300],
                "message_id": message_id, "email_date": email_date}
        if event_date and self.takes_dates:
            args["event_date"] = event_date
            if event_time:
                args["event_time"] = event_time
        data = await self._call("suggest_status", args)
        return str(data.get("outcome") or "")


def run(params: StdioServerParameters, work, *, start_timeout: float = START_TIMEOUT,
        call_timeout: float = CALL_TIMEOUT):
    """Start tailor-mcp, check its tools, run `await work(session)`, close it. Raises TailorError."""

    own: list[Exception] = []

    errlog = tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace")  # noqa: SIM115 - closed below

    async def main():
        try:
            async with stdio_client(params, errlog=cast(TextIO, errlog)) as (read, write), ClientSession(read, write) as session:
                try:
                    with anyio.fail_after(start_timeout):
                        await session.initialize()
                        listed = await session.list_tools()
                except TimeoutError:
                    raise TailorError("start_failed", f"Tailor didn't start within {start_timeout:g} s.") from None
                _check_contract(listed)
                try:
                    return await work(Session(session, call_timeout, _takes_dates(listed)))
                except TailorError:
                    raise
                except Exception as exc:  # the caller's own error: hand it back as it is, after the session closes
                    own.append(exc)
                    return None
        except TailorError:
            raise
        except BaseException as exc:  # noqa: BLE001 - a start or transport failure, possibly in an exception group
            inner = _first_tailor_error(exc)
            if inner is not None:
                raise inner from None
            if isinstance(exc, KeyboardInterrupt | SystemExit):
                raise
            why = _last_line(_stderr_tail(errlog)) or f"{type(exc).__name__}: {exc}"
            raise TailorError("start_failed", f"Tailor's server stopped: {why}"[:300]) from exc

    try:
        result = anyio.run(main)
    finally:
        errlog.close()
    if own:
        raise own[0]
    return result


def _first_tailor_error(exc: BaseException) -> TailorError | None:
    if isinstance(exc, TailorError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            found = _first_tailor_error(sub)
            if found is not None:
                return found
    return None
