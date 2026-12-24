# AI Chat — multi-tab live streaming

Stack: **uv · Pydantic AI · FastAPI · AG-UI · Angular 22**.
Open the same conversation in several tabs, browsers or devices: the agent's answer streams live in all of them.

## Install

Prerequisites: [uv](https://docs.astral.sh/uv/) (Python 3.13 is installed by uv if missing), Node.js with npm.

```powershell
# Backend dependencies (creates backend/.venv)
cd backend
uv sync

# Backend configuration: copy the template, then fill in your model and API keys
copy .env.example .env

# Frontend dependencies
cd ..\frontend
npm install
```

> If `uv run` fails with `uv trampoline failed to canonicalize script path`, the `.venv` launchers
> point to a stale location (common when the project folder moves). Run
> `uv sync --reinstall` in `backend` to regenerate them.

## Run

```powershell
# Backend (http://127.0.0.1:8001)
cd backend
uv run uvicorn app.main:app --reload --port 8001

# Frontend (http://localhost:4200, proxies /api to the backend)
cd frontend
npm start
```

Click **New chat**, send a message, then copy the URL (`http://localhost:4200/#<thread-id>`) into a
second tab. Messages sent from either tab stream in both, and a tab opened mid-answer catches up and
continues live.

> To change port 8001, edit the uvicorn
> `--port` and `frontend/proxy.conf.json`.

## Model configuration

By default the backend uses a fake streaming **demo** model, so no API key is needed. To use a real
model, copy `backend/.env.example` to `backend/.env`, fill it in, and restart the backend. `--reload`
doesn't watch `.env`.

`AGENT_MODEL` picks the model (`<provider>:<model>`). Each provider reads its credentials from its
own environment variables:

| Provider | `AGENT_MODEL` | Credentials |
|---|---|---|
| Demo (default) | `demo` | none |
| OpenAI | `openai:gpt-5.2` | `OPENAI_API_KEY` |
| OpenAI-compatible endpoint (gateway, LiteLLM, vLLM, …) | `openai:<model>` | `OPENAI_API_KEY`, `OPENAI_BASE_URL` |
| Anthropic API | `anthropic:<model>` | `ANTHROPIC_API_KEY` |
| Claude on Microsoft Foundry | `anthropic-foundry:<deployment>` | `ANTHROPIC_FOUNDRY_API_KEY`, `ANTHROPIC_FOUNDRY_RESOURCE` (or `ANTHROPIC_FOUNDRY_BASE_URL`) |

- The OpenAI and Anthropic SDKs are installed. For other providers, add the extra first, e.g.
  `uv add "pydantic-ai-slim[google]"`.
- `.env` is loaded into the process environment at startup. Real environment variables take
  precedence. `.env` and `*.db` are git-ignored.
- `anthropic-foundry:` is defined by this app (`backend/app/agent.py`), not by Pydantic AI: it wires
  an `AsyncAnthropicFoundry` client into Pydantic AI's `AnthropicModel`.

## How the multi-tab streaming works

| Channel | Endpoint | Role |
|---|---|---|
| Command | `POST /api/threads/{id}/runs` → `202 {run_id}` | Starts the agent in a background `asyncio` task, not tied to the request. `409` if a run is already active |
| Subscription | `GET /api/threads/{id}/events` (SSE) | Every tab, including the sender, receives the thread's AG-UI events here |
| Cancel | `POST /api/threads/{id}/runs/{run_id}/cancel` | Stops the run from any tab. The partial answer is kept |
| Threads | `GET/POST /api/threads`, `GET/DELETE /api/threads/{id}` | List, create, inspect (incl. `active_run_id`), delete |

- `backend/app/streaming/runner.py` runs `AGUIAdapter(...).run_stream()` (Pydantic AI → AG-UI events)
  and publishes every event to the thread's channel. It also broadcasts the user's message, so tabs
  other than the sender see it immediately.
- `backend/app/streaming/broker.py` sends each event to every subscriber, numbers the events (SSE
  `id:`), and buffers the current run. A late joiner gets a *snapshot plus a replay of the run so
  far*. A reconnecting tab (`Last-Event-ID`) gets only the events it missed. Event ids include a
  per-channel epoch, so an id from before a server restart gets a fresh snapshot. A slow tab is
  dropped and reconnects, so it can never block the agent.
- `frontend/src/app/core/thread-stream.service.ts` keeps a stream open only while its tab is visible,
  because browsers allow about 6 connections per host over HTTP/1.1. A hidden tab catches up when
  shown again. It also reconnects after proxy errors and when the server's pings stop.
- `frontend/src/app/core/thread-store.ts` turns AG-UI events into Angular signals, keyed by
  message id. Replaying a run from its start never duplicates content. The "generating" state comes
  from broadcast `RUN_*` events, so every tab locks its message box and shows **Stop**.

> The in-memory broker requires a **single** uvicorn worker. For multiple workers or replicas,
> replace it with a Redis Streams implementation behind the same interface (see the implementation
> plan).

## Persistence

Conversations are stored with Pydantic AI's **`ConversationStore`**, through a SQLite backend
(`backend/app/store/sqlite_store.py`, database `backend/chat.db`):

- `conversation_records`: one row per thread (head entry, usage, title, revision, …).
- `conversation_entries`: an append-only log, one row per message, each pointing at its parent.

The AG-UI adapter is given `conversation_store=...`. On each run it loads the thread's conversation,
appends the new turn, runs the agent and saves only the messages the run added. Saves are a
compare-and-swap on `revision`, so concurrent writers can't silently overwrite each other.

- **Stopped runs:** the app saves them (`on_cancel`), so partial answers are kept.
- **Failed runs:** only the user's message is saved. Tabs get a generic error, the details are logged.
- **New threads:** created on the first message. The title comes from that message and never
  replaces one that's already set.

## UI

Angular 22 (standalone, zoneless, signals) styled after the Claude chat interface:

- **Layout:** collapsible sidebar with chats grouped by date, a greeting start screen, and a floating
  message box that grows as you type.
- **Messages:** answers in serif type without bubbles, your messages in soft bubbles, and a copy
  button under each answer.
- **Details:** tool calls as expandable cards, and a pulsing indicator while an answer streams.
- **Theme:** colors and fonts are CSS variables in `frontend/src/styles.css`.
- **Fonts:** Source Serif 4 and Inter, loaded from Google Fonts at runtime. Without internet access
  the app falls back to Georgia and the system font. Font inlining is disabled in `angular.json`, so
  builds work offline.

## Project layout

```
backend/
  app/
    agent.py              Pydantic AI agent + model selection (demo / provider strings / Foundry)
    settings.py           pydantic-settings; loads .env into the environment
    api/threads.py        REST + SSE endpoints
    streaming/broker.py   per-thread fan-out, sequence numbers, replay buffer
    streaming/runner.py   background runs via AGUIAdapter, cancellation
    store/sqlite_store.py ConversationStore backend (SQLite)
    store/repo.py         threads on top of the store
  tests/                  fan-out + store tests
  scripts/e2e_two_tabs.py real HTTP/SSE end-to-end check
frontend/src/app/
  core/                   SSE stream service, REST client, signal store
  features/chat/          chat view, message box, markdown pipe
```

## Tests

```powershell
cd backend
uv run pytest                          # fan-out (two tabs, late joiner, reconnect, cancel, restart) + store contract
uv run python scripts/e2e_two_tabs.py  # real HTTP/SSE: two tabs + late joiner + 409

cd ..\frontend
npm test -- --watch=false              # stream reconnection + event reducer
```

> On Windows, run these outside restricted sandboxes: asyncio needs a loopback socket.

## Known limitations

- **About 6 visible windows per browser:** each visible tab holds one connection. Serving over HTTP/2
  lifts this limit.
- **One worker only:** the broker is in memory (see above).
- **No authentication:** there are no users or thread ownership checks. `ConversationStore` scopes
  (`conversation_scope`) are ready for this.
- **Server restarts:** an answer still being generated during a restart is lost. Everything saved
  before it is kept.
