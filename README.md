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

All endpoints are served under the `/api` prefix (so their paths never collide
with the SPA's client-side routes). In the deployed single-container build the
frontend is served from the same origin at `/`.

| Method | Path | Purpose |
|---|---|---|
| GET  | `/api/health` | liveness + config check (incl. `passcode_required`) |
| GET  | `/api/incidents` · `/api/incidents/{id}` | list / fetch incidents |
| GET  | `/api/templates` | demo incident templates |
| POST | `/api/incidents` | trigger incident (`{"template": ...}` or custom fields) |
| POST | `/api/incidents/{id}/analyze` | run the agent (blocking JSON response) |
| GET  | `/api/incidents/{id}/analyze/stream` | run the agent, **SSE stream** of live tool-call events |
| POST | `/api/incidents/{id}/resolve` | draft postmortem, then mark resolved (blocking) |
| GET  | `/api/incidents/{id}/resolve/stream` | draft postmortem, **SSE stream** of the draft as it's written |
| GET  | `/api/incidents/{id}/postmortem` | raw postmortem markdown |
| POST | `/api/webhooks/sentry` | create an incident from a Sentry issue alert (HMAC-verified when configured) |
| POST | `/api/webhooks/github` | create an incident from a GitHub push to the default branch (HMAC-verified when configured) |
| POST | `/api/demo/reset` | wipe all incidents and re-seed the fixtures |
| POST | `/api/demo/auth` | validate the demo passcode |

Mutating / model-spending endpoints (`/incidents`, `analyze`, `resolve`,
`/demo/reset`) require the demo passcode when `DEMO_PASSCODE` is set — via the
`X-Demo-Passcode` header or a `?passcode=` query param (for SSE). Read-only
endpoints stay open.

The SSE stream emits `start`, `text` (model narration deltas),
`tool_call_started` / `tool_call` / `tool_result` (real events from the
Claude response stream), `diagnosis`, and `done`/`error`. Reconnects are safe:
an in-flight run is shared and its events replayed, never re-run.

## Real-pipeline demo: broken app + Sentry

`demo-data/broken-app/` is a tiny Flask checkout service with an intentional
bug (`qty: 0` → `ZeroDivisionError`). Wire it to a real Sentry project and
point a Sentry webhook at `POST /api/webhooks/sentry` to run the full pipeline
against a real stack trace — see `demo-data/broken-app/README.md` for
step-by-step setup (and a sample payload to simulate the webhook without a
Sentry account).

## Live GitHub demo: push → detect → attribute

This makes the "my deploy broke prod and the agent caught it" story literally
true. A real `git push` opens an incident, and the agent reads the pushed
repo's **actual commits** from the GitHub API to name the offending one — no
fixtures on the trigger side.

How `get_recent_commits` decides: repos present in `demo-data/commits.json`
stay fixture-backed (the demo templates are deterministic); **any other repo is
fetched live from `api.github.com`.** GitHub-push incidents use the
`live-checkout` metrics profile, which is synthesized around the incident's
detection time so symptom onset lands right after the pushed commit — keeping
the agent's timing argument clean on a live-dated incident.

Setup:
1. Create a demo repo on GitHub (e.g. from `demo-data/broken-app/`).
2. In the repo's **Settings → Webhooks → Add webhook**:
   - Payload URL: `https://incidentagent.onrender.com/api/webhooks/github`
   - Content type: `application/json`
   - Secret: match `GITHUB_WEBHOOK_SECRET` on the server
   - Events: **Just the push event**
3. Set `GITHUB_SERVICE` (default `live-checkout`), `GITHUB_WEBHOOK_SECRET`, and
   optionally `GITHUB_TOKEN` on Render.
4. Commit a plausible bad change and `git push`. The incident appears in the
   list within a few seconds (the list auto-polls), then hit **Analyze** — the
   agent pulls the repo's real commits and attributes your push.

Simulate the webhook locally without GitHub (points at a real public repo so
the live commit fetch works):

```bash
curl -X POST localhost:8000/api/webhooks/github \
  -H 'X-GitHub-Event: push' \
  -H 'Content-Type: application/json' \
  --data @demo-data/github-push-sample.json
```

## Config (.env)

- `ANTHROPIC_API_KEY` — required for analyze/postmortem.
- `ANTHROPIC_MODEL` — default `claude-sonnet-4-6`.
- `SLACK_WEBHOOK_URL` — optional; advisories also post to Slack when set.
- `SENTRY_SERVICE` / `SENTRY_REPO` — service/repo attributed to webhook
  incidents (defaults match the broken-app fixtures).
- `SENTRY_CLIENT_SECRET` — optional; when set, Sentry webhooks must carry a
  valid HMAC signature.
- `GITHUB_SERVICE` — service attributed to GitHub-push incidents (default
  `live-checkout`; matches the anchored metrics/traffic fixtures).
- `GITHUB_WEBHOOK_SECRET` — optional; when set, GitHub webhooks must carry a
  valid `X-Hub-Signature-256` HMAC.
- `GITHUB_TOKEN` — optional PAT for the commits API (private repos / higher
  rate limits); public repos work unauthenticated.
- `DEMO_PASSCODE` — optional; when set, gates the mutating/model endpoints
  behind a shared passcode (leave empty for local dev).
- `DATABASE_URL` — SQLite by default; no Postgres needed for the demo.

## Deploying (single container on Render)

The deployed build serves the API **and** the built frontend from one origin,
so there's no CORS and one URL to share. `Dockerfile` builds the frontend and
runs uvicorn; `render.yaml` is a ready-to-use blueprint.

What's already wired for deployment:

- **One container** — a multi-stage `Dockerfile` builds the Vite app and copies
  it into the backend, which serves it from `/` (API stays under `/api`).
- **Single instance (required)** — the SSE run registry is in-process, so
  reconnect/replay only works if every request hits the same process. Keep it
  at one instance; don't enable autoscaling.
- **Ephemeral SQLite** — the DB reseeds to the two fixture incidents on every
  deploy/restart, which doubles as a free reset. No database to provision.
- **Passcode + spend limit** — set `DEMO_PASSCODE` to gate the money endpoints,
  and set a spend limit on the Anthropic key in the Console.

Steps (you'll need a Render account):

1. Push this repo to GitHub (already done).
2. In Render: **New → Blueprint**, point it at the repo. It reads `render.yaml`.
3. Set the secret env vars in the dashboard: `ANTHROPIC_API_KEY`,
   `DEMO_PASSCODE`, and (optional) `SENTRY_CLIENT_SECRET`.
4. Deploy. Render auto-deploys on every push to `main` thereafter.
5. Set a spend limit on the Anthropic API key in the Console.

> If the blueprint errors on `numInstances`, remove that line — Render's free
> plan is single-instance already.

Build the image locally to sanity-check before pushing:

```bash
docker build -t incident-agent .
docker run --rm -p 8000:8000 -e ANTHROPIC_API_KEY=sk-... incident-agent
# open http://localhost:8000
```
