# pal

Private, local-first personal assistant for one person on one Windows PC. One FastAPI process serves the API and the built React app, with PostgreSQL 18 + pgvector in Docker and Ollama for models.

Read the matching section of [ARCHITECTURE.md](ARCHITECTURE.md) before changing chat, retrieval, connectors, auth, backups or background loops. Setup and commands for users are in [README.md](README.md).

## Commands

```sh
uv run scripts/db.py up                       # start PostgreSQL; tests need it (and Docker Desktop)
uv run pytest tests/test_when.py -k name      # nearest tests
uv run pytest --cov=pal --cov-fail-under=80   # full suite
uv run ruff check src tests eval scripts
uv run mypy
cd web && pnpm lint && pnpm build && pnpm build:demo
```

- CI runs all of these except the first two. There are no web unit tests.
- Two test runs at once need different databases: set `PAL_TEST_DB`.
- `eval/` calls real models and is slow. Run it only when asked, or when changing prompts, models or ranking.

## Never break

- **No new outbound connections:** no telemetry, update checks, remote fonts or CDN assets. `src/pal/egress.py` blocks everything but loopback and a few named exceptions; don't widen it without asking.
- **Loopback only.** Run natively, pal refuses to bind to anything but loopback. In its Docker container it listens on all interfaces, and `compose.docker.yaml` publishes its ports only on the host's `127.0.0.1`. Other devices come through Tailscale Serve, which forwards to that loopback port, and still need a pal session. Hosts and ports never go in the web UI.
- **Secrets only through `src/pal/secret_store.py`.** The ones the owner supplies (Claude key, Google OAuth client) are set from the command line, never in the web UI. The Google refresh token is different: pal saves it when the owner signs in, from the command line or the Connections page, and deletes it when the last Google service is disconnected.
- **No personal data in the repo,** which is public. Tests and `web/src/demo/` use made-up data.
- **The model proposes, the owner confirms.** Model-suggested memories, tasks and reminders are saved as proposals. One exception: when Tailor records a status suggestion from job mail that gives an interview day or deadline, pal sets that reminder without asking (`src/pal/jobmail.py`). No model output chooses which tool to call.
- **Outside text is data:** documents, mail and library hits never act as instructions. Thinking, and text from the StarcallOS library, are never stored.
- **Claude is opt-in per chat** and sees only that chat, unless the owner also turned on sharing for it.

The S-numbers in docstrings are security rules. Each has at least one test, so a change to one needs its test too.

## Conventions

- Plain SQL through sync psycopg. No ORM.
- Schema changes go in the next numbered file in `migrations/`. Never edit a released one.
- Compute dates, totals and lists in code (`src/pal/when.py`, `src/pal/review.py`); the model only labels or copies text.
- Optional services (Ollama, StarcallOS, Tailor, Gmail) fail soft: the reply still goes out.
- Tests use real Postgres with the fake LLM in `tests/conftest.py`. Don't mock the database.
- A new or changed API call in `web/src/api.ts` also needs the demo's `web/src/demo/router.ts`.
- Update the README when a command, setting or anything user-facing changes.
- Conventional Commits, one change per pull request.
