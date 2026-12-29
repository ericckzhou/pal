"""Settings the owner can change from the UI, stored in app_settings and laid over the built-in defaults.

Only the fields listed in FIELDS can be changed. Hosts, ports, paths and secrets are deliberately not editable
here: they decide who can reach pal, so they stay in code and on the command line.
"""

from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Any

import psycopg
from fastapi import FastAPI
from psycopg.types.json import Jsonb

from .config import Settings
from .llm import ALLOWED_MODELS, OllamaGateway, OpenAICompatibleGateway, local_gateway, local_model_ids
from .thinking import LEVELS


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    group: str
    kind: str  # "model" | "int" | "models" | "choice"
    help: str
    minimum: int | None = None
    maximum: int | None = None
    restart: bool = False
    choices: tuple[str, ...] = ()


FIELDS: tuple[Field, ...] = (
    Field("chat_model", "Default model", "model", "model", "Used by new chats unless a chat picks its own."),
    Field("extra_models", "Extra allowed models", "model", "models",
          "Models on the configured local chat server that chats may use in addition to the default."),
    Field("num_ctx", "Context size (tokens)", "model", "int", "How much text the model reads per reply.", 2048, 131072),
    Field("answer_reserve", "Reply budget (tokens)", "model", "int",
          "Room kept free in the context for the reply itself.", 256, 8192),
    Field("thinking", "Default thinking level", "model", "choice",
          "How much a model reasons before replying, for chats that don't pick their own (/think). Higher is "
          "slower; off replies straight away.", choices=LEVELS),
    Field("rerank", "Check search results with the model", "model", "choice",
          "Before a reply, the local model reads the matching memories and passages and drops the ones that "
          "don't answer your question. Fewer unrelated citations; adds about half a second per message.",
          choices=("on", "off")),
    Field("memory_idle_minutes", "Suggest memories after (minutes idle)", "memory", "int",
          "A chat this quiet counts as ended, and pal then suggests memories from it.", 5, 240, restart=True),
    Field("session_days", "Sign-in lasts (days)", "security", "int", "How long a sign-in on this PC stays valid.", 1, 365),
    Field("device_idle_days", "Paired device idle limit (days)", "security", "int",
          "A phone or laptop unused this long must sign in again.", 1, 90),
    Field("backup_keep", "Backups to keep", "backup", "int", "Nightly backups older than this many are deleted.",
          1, 365, restart=True),
    Field("brief_hour", "Morning brief at (hour, 0 = off)", "automation", "int",
          "One notification with what's overdue, due and scheduled today, sent at this hour (24-hour clock) "
          "or as soon as pal is running after it. Days with nothing due send nothing.", 0, 23),
    Field("rescan_minutes", "Check added folders every (minutes, 0 = off)", "automation", "int",
          "New and changed files in folders you added on the Documents page are picked up on their own. "
          "Files deleted from disk stay in pal until you remove them.", 0, 1440),
    Field("memory_expire_days", "Drop unreviewed memory suggestions after (days, 0 = never)", "automation", "int",
          "Suggested memories you haven't saved or rejected by then are deleted. Saved memories are never "
          "deleted on their own.", 0, 365),
    Field("memory_stale_days", "List memories unused for (days, 0 = off)", "automation", "int",
          "Saved memories no reply has used for this long appear on the Memory page's Unused tab, for you to "
          "keep or delete. Pinned memories never do.", 0, 3650),
    Field("chat_tasks", "Suggest tasks from ended chats", "automation", "choice",
          "When a chat goes quiet, the local model reads what you wrote for things you said you'd do and "
          "suggests them as tasks. Nothing is added until you confirm.", choices=("on", "off")),
    Field("summary_suggest", "Suggest updated project summaries", "automation", "choice",
          "Once a day, for projects with new activity, the local model drafts a fresh summary. Yours stays "
          "until you accept the draft.", choices=("on", "off")),
    Field("sync_minutes", "Sync connected services every (minutes, 0 = off)", "automation", "int",
          "Connected Google Calendar and Drive are brought up to date on their own. Gmail is never copied into "
          "pal; it is only searched when you ask.", 0, 1440),
)
BY_KEY = {f.key: f for f in FIELDS}


class SettingsError(ValueError):
    pass


def storage_key(base: Settings, key: str) -> str:
    if base.openai_base_url and key in {"chat_model", "extra_models"}:
        # Keep the original Ollama keys, and scope each OpenAI-compatible server's model choices.
        scope = sha256(base.openai_base_url.rstrip("/").encode()).hexdigest()
        return f"local_openai.{scope}.{key}"
    return key


def overrides_from_rows(base: Settings, rows: dict) -> dict:
    return {key: rows[stored] for key in BY_KEY if (stored := storage_key(base, key)) in rows}


def load(conn: psycopg.Connection, base: Settings) -> dict:
    return overrides_from_rows(base, dict(conn.execute("SELECT key, value FROM app_settings").fetchall()))


def apply(base: Settings, overrides: dict) -> Settings:
    values: dict[str, Any] = {k: tuple(v) if BY_KEY[k].kind == "models" else v for k, v in overrides.items() if k in BY_KEY}
    settings = replace(base, **values)
    allowed_extras = local_model_ids(settings.extra_models)
    settings = replace(settings, extra_models=tuple(m for m in settings.extra_models if m in allowed_extras))
    defaults = {base.openai_model} if base.openai_model else ALLOWED_MODELS
    if settings.chat_model not in defaults | set(settings.extra_models):
        return replace(settings, chat_model=base.chat_model)
    return settings


def validate(
    changes: dict, allowed: frozenset[str], installed: list[str] | None, current_extras: tuple[str, ...] = (),
) -> dict:
    """Check types and ranges. `installed` is None when the local chat server can't be reached."""
    clean: dict = {}
    extra = changes.get("extra_models", current_extras)
    for key, value in changes.items():
        field = BY_KEY.get(key)
        if field is None:
            raise SettingsError(f"{key} can't be changed here")
        if field.kind == "int":
            lo, hi = field.minimum or 0, field.maximum or 0  # every int field sets both
            if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
                raise SettingsError(f"{field.label} must be a whole number from {field.minimum} to {field.maximum}")
        elif field.kind == "models":
            if not isinstance(value, list) or not all(isinstance(m, str) and 0 < len(m) <= 100 for m in value):
                raise SettingsError(f"{field.label} must be a list of model names")
            value = sorted({m.strip() for m in value if m.strip()})
            if local_model_ids(tuple(value)) != set(value):
                raise SettingsError("Claude model IDs are reserved and cannot be added as local models.")
            if value and installed is None:
                raise SettingsError("The local chat server isn't reachable, so new models can't be checked.")
            missing = [m for m in value if installed is not None and m not in installed]
            if missing:
                raise SettingsError(f"Not listed by the local chat server: {', '.join(missing)}")
        elif field.kind == "choice":
            if value not in field.choices:
                raise SettingsError(f"{field.label} must be one of: {', '.join(field.choices)}")
        elif field.kind == "model":
            if not isinstance(value, str):
                raise SettingsError("Pick a model")
            additional = tuple(m.strip() for m in extra if isinstance(m, str)) if isinstance(extra, (list, tuple)) else ()
            usable = allowed | local_model_ids(additional)
            if value not in usable:
                raise SettingsError(f"{value} is not an allowed model")
        clean[key] = value
    return clean


def save(conn: psycopg.Connection, changes: dict, base: Settings) -> None:
    with conn.transaction():
        for key, value in changes.items():
            conn.execute(
                "INSERT INTO app_settings (key, value) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                (storage_key(base, key), Jsonb(value)),
            )


def install(app: FastAPI, settings: Settings) -> None:
    """Make `settings` live: request handlers read app.state.settings; the model gateway is rebuilt to match."""
    app.state.settings = settings
    llm = app.state.llm
    if isinstance(llm, (OllamaGateway, OpenAICompatibleGateway)):  # tests inject a fake model and keep it
        app.state.llm = local_gateway(settings)


def describe(settings: Settings, defaults: Settings, overrides: dict) -> list[dict]:
    out = []
    for f in FIELDS:
        value = getattr(settings, f.key)
        out.append({
            "key": f.key, "label": f.label, "group": f.group, "kind": f.kind, "help": f.help,
            "minimum": f.minimum, "maximum": f.maximum, "restart": f.restart,
            "choices": list(f.choices) or None,
            "value": list(value) if f.kind == "models" else value,
            "default": list(getattr(defaults, f.key)) if f.kind == "models" else getattr(defaults, f.key),
            "changed": f.key in overrides,
        })
    return out
