# Incident Agent

[![CI](https://github.com/ShreyanshMisra/IncidentAgent/actions/workflows/ci.yml/badge.svg)](https://github.com/ShreyanshMisra/IncidentAgent/actions/workflows/ci.yml)
[![Live demo](https://img.shields.io/badge/live%20demo-incidentagent.onrender.com-4f46e5)](https://incidentagent.onrender.com)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

An autonomous incident-response agent. Given a production alert, Claude pins down when the symptoms began, reads the recent commits and their diffs, and names the deploy that caused it. It also says so when no deploy did. Every claim is checked against what the tools actually returned, and the full evidence trail is stored next to the diagnosis.

**[Open the live demo →](https://incidentagent.onrender.com)** The demo runs on a free instance, so the first load takes about 20–30 seconds while the server wakes up. It opens with a finished sample investigation; trigger a fresh incident to watch the agent work live.

![Diagnosis for INC-2026-0714](docs/diagnosis.png)

<details>
<summary>Evidence panel: metrics with onset and deploy markers, candidate commits with diffs, cited runbook, impact math, raw tool trace</summary>

![Evidence panel](docs/evidence-panel.png)

</details>

## What it does

1. **Pins symptom onset** from the service's metrics, not from the (later) alert time.
2. **Attributes the cause.** It reads recent commits *with their diffs* and names one only if it landed before onset *and* its change explains the symptoms. Harmless commits near onset, such as copy changes, logging, or flags that default off, are rejected. A commit that landed *after* onset is rejected by the validator outright. For outages with no deploy behind them (a downstream API outage, a traffic surge) it answers `unknown` instead of blaming an innocent commit.
3. **Cites a runbook.** It searches the team's runbooks (TF-IDF, boosted by the service each runbook declares) and cites the one the mitigation comes from.
4. **Estimates impact** with the arithmetic shown: affected users, failed requests or events, and revenue at risk.
5. **Posts a Slack-style advisory**, delivered to Slack if `SLACK_WEBHOOK_URL` is set.
6. **On resolve, drafts a blameless postmortem**, streamed live.

## Architecture

```mermaid
flowchart LR
    subgraph Triggers
        UI[React UI<br/>template / custom]
        SW[Sentry webhook<br/>HMAC-verified]
        GW[GitHub push webhook<br/>HMAC-verified]
    end

    subgraph Container["Single container (FastAPI + built React app)"]
        API[FastAPI /api]
        RL[Rate limits<br/>per-IP + daily budget]
        REG[SSE run registry<br/>one worker per incident<br/>event ids + Last-Event-ID resume]
        DB[(SQLite, WAL<br/>diagnosis + evidence_json)]
    end

    subgraph Loop["Claude tool-use loop (agent.py)"]
        M[get_service_metrics] --> C[get_recent_commits<br/>with diffs]
        C --> R[search_runbooks]
        R --> I[estimate_impact]
        I --> S[submit_diagnosis]
        S -- "ungrounded → is_error, retry" --> C
    end

    UI & SW & GW --> API
    API --> RL --> REG --> Loop
    C -. "fixture repos / live GitHub API" .- GH[(GitHub)]
    S --> V{grounding<br/>validator}
    V -- ok --> DB
    DB --> ADV[Slack advisory] --> PM[Postmortem stream]
    REG -- SSE --> UI
```

- **One execution path.** Analyses and postmortems start only through the SSE registry (`streams.py`). Each runs once per incident in a worker thread with its own DB session. Duplicate or reconnecting clients attach to the run in flight and resume after the last event id they saw. A reconnect for a run that has already finished never starts a new one.
- **Grounding validator.** `submit_diagnosis` is checked against this run's tool results. The cited commit must be one that `get_recent_commits` returned and must have landed before onset. The runbook must be one that `search_runbooks` returned. If metrics or traffic data were missing, `high` confidence is refused and the reasoning must say what was missing. A failed check goes back to Claude as a tool error, and it corrects itself within the same run.
- **The loop always terminates in a diagnosis.** The last turn forces `submit_diagnosis` on models that support a forced `tool_choice`; on newer models it sends an explicit instruction instead. If the model still doesn't submit, the server stores a low-confidence placeholder (commit `unknown`) built from the evidence gathered, instead of failing the request.
- **Evidence is persisted.** `evidence_json` holds the ordered tool calls with their inputs, *raw* outputs and timings, plus the validation rejections, model, token usage (including cache reads) and duration. The UI renders it as the Evidence panel; `GET /api/incidents/{id}/evidence` returns it raw.

## Evaluation & reliability

`backend/evals/` is an opt-in suite with six scenarios. It runs the real agent loop against the fixtures:

| Scenario | Kind | What makes it hard |
|---|---|---|
| `checkout-pool-exhaustion` | deploy | distractor 7 min before the culprit and a commit 2 min *after* onset |
| `webhook-secret-rotation` | deploy | harmless logging commit 8 min earlier |
| `sentry-zero-division` | deploy | live-dated incident; fixtures re-anchored on "now" |
| `carrier-api-outage` | non-deploy | downstream outage; one in-window commit to resist blaming |
| `flash-sale-surge` | non-deploy | traffic quadruples; a homepage copy change makes a tempting scapegoat |
| `inventory-missing-metrics` | incomplete evidence | no metrics or traffic data; must not claim high confidence |

It scores **commit accuracy**, **false-positive blame rate** (a commit named on a non-deploy incident), **runbook recall**, **citation faithfulness** (whether the first submission passed grounding), **confidence calibration**, **cost per investigation**, **latency**, and **prompt-cache hit rate**.

```bash
cd backend
ANTHROPIC_API_KEY=sk-ant-... uv run python -m evals.run_evals --runs 3
# → prints a Markdown table; also writes evals/results/latest.{md,json}
```

> **Results:** _not yet recorded._ Run the command above and paste
> `evals/results/latest.md` here. The suite calls the real API, so it isn't part of CI.

CI (`.github/workflows/ci.yml`) runs ruff, 88 pytest tests, ESLint, the Vite build, and a Docker build with a production smoke test. The pytest suite covers the agent loop against a scripted fake Claude client: grounding rejections, missing evidence, tool-error recovery, the forced final turn, and the fallback diagnosis. It also covers SSE replay and resume, rate limits, webhook secrets, and SPA path containment.

## Demo vs. production boundaries

| Live | Simulated |
|---|---|
| Claude tool-use loop, streamed over SSE | Service metrics (`demo-data/metrics.json`) |
| Grounding validation and persisted evidence | Traffic and revenue profiles (`demo-data/traffic.json`) |
| Sentry and GitHub webhooks (HMAC-verified) | Commits for the `acme/*` fixture repos, with hand-written diffs |
| Live GitHub commit and diff fetch for any other repo | Runbooks are sample documents |
| Slack delivery when `SLACK_WEBHOOK_URL` is set | SQLite, which resets on every deploy (doubles as a free reset) |

Metrics for webhook-triggered incidents are synthesized or re-anchored around the detection time so the timing argument holds on a live-dated incident. The precomputed sample investigation is labeled **SAMPLE** in the UI. Its tool trace comes from running the real tools at startup; only its diagnosis text was written ahead of time.

## Quick start

Prerequisites: Python 3.11+, [uv](https://docs.astral.sh/uv/), Node 20+, and an Anthropic API key.

```bash
cp .env.example .env    # add your ANTHROPIC_API_KEY

# backend
cd backend
uv sync
uv run uvicorn app.main:app --reload --port 8000

# frontend (new terminal)
cd frontend
npm install
npm run dev             # http://localhost:5173
```

Open the UI, go to **Trigger**, fire a sample incident, then click **Analyze incident** and watch the live agent feed. When it finishes, click **Resolve & generate postmortem**. Use **Reset demo data** on the list view between runs.

Tests and lint (no API key needed):

```bash
cd backend && uv run ruff check . && uv run pytest
cd frontend && npm run lint && npm run build
```

## Webhooks

### GitHub: push → detect → attribute

A real `git push` opens an incident. The agent then reads the pushed repo's **actual commits and diffs** from the GitHub API to name the offender. Repos in `demo-data/commits.json` stay fixture-backed; any other repo is fetched live, with responses cached for 60 seconds.

1. In the repo's **Settings → Webhooks → Add webhook**:
   - Payload URL: `https://<your-host>/api/webhooks/github`
   - Content type: `application/json`
   - Secret: the same value as `GITHUB_WEBHOOK_SECRET` on the server
   - Events: **Just the push event**
2. Set `GITHUB_WEBHOOK_SECRET`, and optionally `GITHUB_TOKEN` (for private repos or higher rate limits).
3. Push a plausible bad change to the default branch. The incident appears in the list within a few seconds.

To simulate locally without GitHub (this points at a real public repo, so the live fetch works):

```bash
curl -X POST localhost:8000/api/webhooks/github \
  -H 'X-GitHub-Event: push' -H 'Content-Type: application/json' \
  --data @demo-data/github-push-sample.json
```

### Sentry: real stack trace

`demo-data/broken-app/` is a tiny Flask service with a real bug (`qty: 0` raises `ZeroDivisionError`). Point a Sentry webhook at `POST /api/webhooks/sentry` and set `SENTRY_CLIENT_SECRET`; `demo-data/broken-app/README.md` walks through the setup. The `broken-checkout` metrics and commits re-anchor on the incident's detection time, so a live Sentry alert lines up with the culprit commit.

**In production (`ENVIRONMENT=production`), a webhook whose secret is unset returns 503** rather than accepting unsigned requests.

## Security & cost controls

- **Spend limits.** Each client IP gets `RUNS_PER_IP_PER_HOUR` new agent runs per hour, and all clients share a budget of `RUNS_PER_DAY` runs per UTC day. Attaching to a run already in flight is free. Also set a spend limit on the API key in the Anthropic Console.
- **Passcode (optional).** With `DEMO_PASSCODE` set, the browser exchanges the passcode once for a short-lived **HttpOnly** session cookie, so it never appears in a URL. Reads stay open; anything that creates incidents or spends money requires the passcode.
- **No API schema in production.** `/docs`, `/redoc` and `/openapi.json` are disabled.
- **Static file containment.** The SPA handler resolves each request path and serves it only if it stays inside the build directory.

## API

All endpoints are under `/api`.

| Method | Path | Purpose |
|---|---|---|
| GET  | `/api/health` | liveness/config check (Render's health check) |
| GET  | `/api/incidents` · `/api/incidents/{id}` | list / fetch incidents (with live-run flags) |
| GET  | `/api/incidents/{id}/evidence` | persisted tool trace, usage, and rejections |
| GET  | `/api/templates` · `/api/services` | demo templates; which services have metrics/traffic, fixture repos |
| POST | `/api/incidents` | trigger an incident (`{"template": ...}` or custom fields) |
| GET  | `/api/incidents/{id}/analyze/stream` | start or attach to an analysis, **SSE** |
| GET  | `/api/incidents/{id}/resolve/stream` | start or attach to a postmortem draft, **SSE** |
| GET  | `/api/incidents/{id}/postmortem` | raw postmortem markdown |
| POST | `/api/webhooks/sentry` · `/api/webhooks/github` | create incidents from webhooks |
| POST | `/api/demo/reset` | re-seed fixtures (409 while a run is active) |
| POST | `/api/demo/auth` | exchange the passcode for a session cookie |

SSE events carry ids and include `start`, `text`, `notice`, `tool_call_started`, `tool_call`, `tool_result` (each keyed by `tool_use_id`), `diagnosis_rejected`, `diagnosis`, and `done`/`error`.

## Deploying (Render, single container)

`Dockerfile` builds the frontend and installs the backend from `uv.lock`; `render.yaml` is a ready-to-use blueprint. Its health check is `/api/health`. Keep the service to **one instance**: the run registry and rate limiters live in process.

1. In Render: **New → Blueprint**, then point it at this repo.
2. Set `ANTHROPIC_API_KEY`, plus `DEMO_PASSCODE`, `SENTRY_CLIENT_SECRET` and `GITHUB_WEBHOOK_SECRET` as needed.
3. Deploy. Render redeploys on every push to `main`.

```bash
docker build -t incident-agent .
docker run --rm -p 8000:8000 -e ANTHROPIC_API_KEY=sk-ant-... incident-agent
```

## Project structure

```
backend/
  app/agent.py        Claude tool-use loop, grounding validator, forced final turn
  app/tools.py        metrics / commits (+diffs, live GitHub) / runbooks / impact
  app/streams.py      SSE run registry (single execution path, resumable)
  app/ratelimit.py    per-IP + daily run budgets
  app/main.py         API, auth cookie, webhooks, SPA serving
  evals/              opt-in eval suite (scenarios.json, run_evals.py)
  tests/              pytest suite (fake Claude client, no API key needed)
frontend/             React + Vite UI (list / trigger / detail + Evidence panel)
runbooks/             Markdown runbooks the agent searches
demo-data/            fixtures: incidents, commits (with diffs), metrics, traffic
```

## Known limitations

- Metrics, traffic, and fixture commits are simulated; there is no real observability backend.
- Runbook retrieval is TF-IDF, not semantic search. It works for a small, well-labeled corpus.
- The grounding validator checks *citations* (commit, runbook, timing, missing evidence), not the prose. A grounded citation can still come with a wrong argument, which is why the evidence is shown alongside it.
- State lives in one process (SQLite, run registry, rate limits), so the app can't scale horizontally as written.
- Per-IP limits use proxy headers and are best-effort; the global daily budget is the hard cap.

## License

[MIT](LICENSE)
