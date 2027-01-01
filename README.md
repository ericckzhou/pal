# pal

[![CI](https://github.com/ericckzhou/pal/actions/workflows/ci.yml/badge.svg)](https://github.com/ericckzhou/pal/actions/workflows/ci.yml)

**A private AI assistant that runs on your own PC.** It answers from your notes and documents with citations, and it can only *suggest* changes. Nothing happens until you confirm it.

The AI model, the database and the web app all run on your machine, so your conversations and files stay there. You use pal in a browser on the PC, or on your phone or laptop through [Tailscale](https://tailscale.com/).

**[Try the demo →](https://pal-assistant-demo.vercel.app)** The real web app with made-up data. No AI is running behind it, and nothing you type is saved.

![A chat in pal: an answer citing a lease document, and a drafted reminder waiting for confirmation](docs/screenshots/chat.png)

## What it does

- **Chat with sources.** Answers draw on your memories, documents, notes and past chats, and each one says where it came from. If nothing you've stored fits the question, pal sends the model nothing, so it can't cite something unrelated. **Why these sources?** under each answer shows how pal picked them. On a held-out test set, it finds the right item for 97% of questions ([results](eval/RETRIEVAL.md)).
- **Memory.** Say "remember that…" to save a fact. pal also suggests memories from your chats, and none is saved until you approve it. When a fact changes, pal suggests replacing the old memory, and the old one stays restorable.
- **Documents.** Upload PDFs, Markdown or text files, or add a whole folder. It reads tables and scanned pages too. Folders are rescanned on their own.
- **Projects, tasks and reminders.** Each project has a page with its tasks, notes, memories, documents and reminders. Repeating reminders keep their local time when the clocks change. You can add items yourself with `/task`, `/remind`, `/note`, `/decision` and `/project`.
- **Briefs and digests.** A morning notification lists what's due that day. A Monday digest covers last week and this week. Both come from plain database queries, not the AI. An **Attention** list on the Status page shows work that has gone quiet.
- **Upkeep suggestions.** pal suggests tasks from things you said you'd do, drafts project summaries, and flags unused or duplicate memories. Nothing changes until you accept a suggestion.
- **Your devices.** Pair a phone or laptop with a one-time code, then sign in with a passkey.
- **Optional connections.** Google Calendar, Drive and Gmail (read-only); a [StarcallOS](https://github.com/ericckzhou/StarcallOS) library; and job replies for [Tailor](https://github.com/ericckzhou/tailor). See [docs/connections.md](docs/connections.md).

![The Projects page: project cards with open and overdue tasks](docs/screenshots/projects.png)

## Privacy and security

pal trusts the PC it runs on and nothing else.

- **Local-only network.** pal only accepts connections from the PC itself. Other devices reach it over Tailscale (HTTPS) and still have to sign in.
- **No internet access by default.** When pal starts, it blocks itself from connecting out. The exceptions are all opt-in:
  - **Claude chats.** With an Anthropic API key saved, you can pick a Claude model for a single chat. Only that chat's messages are sent. Memories and documents are sent only if you tick "Share matching memories and documents with Claude" for that chat.
  - **Google connections.** Calendar and Drive are copied to this PC. Gmail is searched live and never stored.
  - **PDF reader setup.** A one-time model download.

  The block applies to pal's own process, not to other programs such as Ollama or Docker.
- **The AI can't act on its own.** Anything it drafts (memories, tasks, reminders) waits for your approval. Text in your documents and emails is treated as content, never as instructions.
- **No secrets in files.** The database password and API keys are kept in Windows Credential Manager (or a private folder with Docker). Your password is stored only as a hash.
- **Encrypted backups.** pal backs up the database every night and keeps the last 14, encrypted. Each Sunday it checks that the newest backup restores, and it warns you if a backup or that check fails.
- **StarcallOS and Tailor run as you, with no sandbox.** Point pal only at copies you trust. Details are in [docs/connections.md](docs/connections.md).

> **Important:** run `uv run pal backup-key --show` once and keep the key safe and offline. Without it, your backups can't be opened after a reinstall.

## Getting started

### Windows

You need Windows 10 or 11, plus [Python 3.13](https://www.python.org/) with [uv](https://docs.astral.sh/uv/), [Docker Desktop](https://www.docker.com/products/docker-desktop/), [Ollama](https://ollama.com/), and [Node.js](https://nodejs.org/) with [pnpm](https://pnpm.io/).

From the project folder:

```sh
ollama pull qwen3.5:4b              # chat model
ollama pull nomic-embed-text        # search model
uv run scripts/db.py up             # start the database (creates its password the first time)
uv sync && uv run pal migrate       # install pal and set up the database
cd web && pnpm install && pnpm build && cd ..   # build the web app
uv run pal pdf-models               # optional: better PDF reading (one-time download)
uv run pal set-password
uv run pal serve
```

Then open **http://127.0.0.1:8765**.

#### Use Strata for local chat (optional)

Start the Strata model server. On the same PC, copy [`.env.example`](.env.example)
to `.env`, uncomment `PAL_OPENAI_BASE_URL` and `PAL_OPENAI_MODEL`, and set the
model to the exact ID advertised by `/v1/models`. From the project folder:

```powershell
Copy-Item .env.example .env  # only if you don't already have a .env
# Edit .env before starting pal
uv run --env-file .env pal serve
```

An existing `.env` can be edited in place. `pal serve` does not read it on its
own; use `--env-file` as shown, or set the environment variables in the shell.
Keep credentials out of `.env`; pal uses the OS credential store.

No cloud key is used. The server needs `/models` and `/chat/completions` under
that base URL, including SSE for chat and JSON Schema output for structured
features. Ollama still serves `nomic-embed-text` for search; you can skip pulling
`qwen3.5:4b` if you only use Strata for chat. The context limit itself is set in
Strata; pal's Settings → Context size controls how much text pal sends.
If Ollama is down, Status warns that search falls back to keywords. Strata can
still reply. If a reply reaches its token budget, pal keeps the partial text
and shows a notice in the chat. If thinking uses the entire budget, raise the
reply budget or lower the thinking level and resend.

Comment out both `PAL_OPENAI_*` lines in `.env` (or unset both variables if you
set them in the shell) to use native Ollama chat again. A host's loopback is not
reachable from inside pal's default Docker container; these instructions are
for pal running natively.

**Extras:**

- **Use pal from other devices:** run `tailscale serve --bg http://127.0.0.1:8765`, then pair a device from the **Devices** page (or with `uv run pal pair --name Phone`).
- **Start pal when you sign in:** run `powershell -File scripts/install-autostart.ps1`. It starts Docker, Ollama and pal, and writes logs to `%LOCALAPPDATA%\pal\logs\pal.log`. To undo it: `Unregister-ScheduledTask -TaskName pal -Confirm:$false`.
- **Use Claude:** run `uv run pal claude-key --set`, then restart pal. Claude models appear in the model picker.

### Linux and Mac (Docker)

```sh
bash scripts/pal-docker.sh setup    # builds and starts everything, downloads the models, asks for your password
```

Then open **http://127.0.0.1:8765**. Use `pal-docker.sh up` / `down` / `logs` to start, stop or follow the log, and `pal-docker.sh pal <command>` to run any command below. Data is kept in `~/.local/share/pal-docker` (change it with `PAL_HOME`; change the port with `PAL_PORT`). To add documents, start pal with `PAL_DOCS=/path/to/folder`, then run `pal-docker.sh pal ingest /docs`. The AI runs on the CPU in this setup.

## Commands

Run each one as `uv run pal <command>`.

| Command | What it does |
|---|---|
| `serve` | Start pal (updates the database first if needed) |
| `set-password` | Change your password and sign out every device |
| `ingest <path>` | Add or re-read a file or folder |
| `pair --name <name>` / `devices` / `revoke-device <name>` | Pair, list or remove devices |
| `revoke-sessions` | Sign out every device now |
| `backup [--check]` | Back up now (`--check` also tests the restore) |
| `backup-key --show` / `--set` | Show the backup key, or restore it on a new install |
| `decrypt-backup <file> <out>` | Turn a backup into a plain database dump |
| `claude-key --set` / `--clear` | Save or remove your Anthropic API key |
| `google-client`, `connect`, `disconnect`, `connections`, `drive-folders` | Google setup; see [docs/connections.md](docs/connections.md) |

Most settings, such as available models, thinking level and automation schedules, are on the **Settings** and **Schedule** pages. Lower-level defaults are in [src/pal/config.py](src/pal/config.py).

## Tech stack

Python 3.13 · FastAPI · PostgreSQL 18 with pgvector · Ollama (`qwen3.5:4b`, `nomic-embed-text`) · Docling · React 19 + TypeScript + Vite · passkeys (WebAuthn) · Tailscale · pytest, ruff, mypy, ESLint, GitHub Actions

Search combines full-text and vector search, merged by rank. How the parts fit together, and why, is in **[ARCHITECTURE.md](ARCHITECTURE.md)**.

## For developers

```
src/pal/      server, CLI and features      web/        React app (built to web/dist)
migrations/   SQL migrations, in order      tests/      pytest (real Postgres, fake LLM)
eval/         model and search evaluations  scripts/    DB, autostart, Docker, demo helpers
```

```sh
uv run pytest --cov=pal                                   # needs the database; uses "pal_test" (override with PAL_TEST_DB)
uv run ruff check src tests eval scripts && uv run mypy   # lint and type-check
cd web && pnpm lint                                       # web lint
cd web && pnpm build:demo                                 # demo build with made-up data (web/dist-demo)
uv run python eval/retrieval_eval.py --write              # re-measure search quality
```

## Contributing

Bug reports and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately, as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE)
