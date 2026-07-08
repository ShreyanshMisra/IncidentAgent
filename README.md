# Incident Agent

A demo-scale **autonomous incident response agent**. Given a production alert
(simulated, or a real Sentry webhook), it:

1. Pulls the service metrics to pin symptom onset, then identifies the likely
   offending commit by correlating its deploy time with that onset.
2. Retrieves the relevant runbook (local TF-IDF search).
3. Estimates user and dollar impact — with the math shown.
4. Produces a Slack-style advisory post.
5. On resolve, auto-drafts a structured markdown postmortem (streamed live).

The React frontend streams the agent's **real tool-call events live** (SSE)
while it works, then renders the diagnosis, the advisory as a Slack-style
card, and the postmortem as formatted HTML.

## Project structure

```
incident-agent/
  backend/              FastAPI app (Python 3.11+), SQLite, Anthropic SDK
    app/agent.py        Claude tool-use loop (claude-sonnet-4-6, streaming)
    app/tools.py        get_service_metrics / get_recent_commits /
                        search_runbooks / estimate_impact
    app/streams.py      SSE run registry (one Claude loop per incident)
    app/advisory.py     Slack-mrkdwn advisory formatting (+ optional webhook)
  frontend/             React + Vite UI (list / trigger / detail views)
  runbooks/             Markdown runbooks the agent searches
  demo-data/            Fixtures: incidents, commits, traffic
    broken-app/         Intentionally buggy Flask service for the Sentry demo
    sentry-webhook-sample.json
  .env.example          Config template (copy to .env)
```

## Quick start

Prereqs: Python 3.11+, Node 18+, an Anthropic API key.

```bash
cp .env.example .env    # add your ANTHROPIC_API_KEY

# backend
cd backend
uv venv && uv pip install -r requirements.txt
uv run uvicorn app.main:app --reload --port 8000

# frontend (new terminal)
cd frontend
npm install
npm run dev             # http://localhost:5173
```

Open the UI → **Trigger** → fire a sample incident → **Analyze incident**
(watch the live agent feed) → **Resolve & generate postmortem**. Use
**Reset demo data** on the list view to clear triggered incidents between runs.

## Tests

The tool functions and the Sentry webhook parser are covered by pytest (no API
key needed — they run against the local fixtures):

```bash
cd backend
uv run --group dev pytest        # or: uv pip install --group dev && pytest
```

## API

| Method | Path | Purpose |
|---|---|---|
| GET  | `/health` | liveness + config check |
| GET  | `/incidents` · `/incidents/{id}` | list / fetch incidents |
| GET  | `/templates` | demo incident templates |
| POST | `/incidents` | trigger incident (`{"template": ...}` or custom fields) |
| POST | `/incidents/{id}/analyze` | run the agent (blocking JSON response) |
| GET  | `/incidents/{id}/analyze/stream` | run the agent, **SSE stream** of live tool-call events |
| POST | `/incidents/{id}/resolve` | draft postmortem, then mark resolved (blocking) |
| GET  | `/incidents/{id}/resolve/stream` | draft postmortem, **SSE stream** of the draft as it's written |
| GET  | `/incidents/{id}/postmortem` | raw postmortem markdown |
| POST | `/webhooks/sentry` | create an incident from a Sentry issue alert |
| POST | `/demo/reset` | wipe all incidents and re-seed the fixtures |

The SSE stream emits `start`, `text` (model narration deltas),
`tool_call_started` / `tool_call` / `tool_result` (real events from the
Claude response stream), `diagnosis`, and `done`/`error`. Reconnects are safe:
an in-flight run is shared and its events replayed, never re-run.

## Real-pipeline demo: broken app + Sentry

`demo-data/broken-app/` is a tiny Flask checkout service with an intentional
bug (`qty: 0` → `ZeroDivisionError`). Wire it to a real Sentry project and
point a Sentry webhook at `POST /webhooks/sentry` to run the full pipeline
against a real stack trace — see `demo-data/broken-app/README.md` for
step-by-step setup (and a sample payload to simulate the webhook without a
Sentry account).

## Config (.env)

- `ANTHROPIC_API_KEY` — required for analyze/postmortem.
- `ANTHROPIC_MODEL` — default `claude-sonnet-4-6`.
- `SLACK_WEBHOOK_URL` — optional; advisories also post to Slack when set.
- `SENTRY_SERVICE` / `SENTRY_REPO` — service/repo attributed to webhook
  incidents (defaults match the broken-app fixtures).
- `DATABASE_URL` — SQLite by default; no Postgres needed for the demo.
