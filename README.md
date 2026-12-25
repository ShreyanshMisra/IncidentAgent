# Incident Agent

Most incident tools tell you which commit probably broke production. This one takes the commit out and replays the outage to see if it still happens.

![The checkout outage with commit a1b2c3d switched off: failures drop from 9.8% to 1.7%](docs/replay.png)

In the sample checkout outage, a slow payments gateway alone fails 1.7% of requests. Commit `a1b2c3d` alone fails 0.5%, the same as a normal day. Together they fail 9.8%. Neither one looks guilty alone, so reading diffs or lining up timestamps gives you half the answer.

## Try it

```bash
cd frontend && npm ci && npm run build
cd ../backend && FRONTEND_DIST_DIR=../frontend/dist uv run uvicorn app.main:app
```

Open http://localhost:8000. No API key is needed. Set `ANTHROPIC_API_KEY` to have Claude run the investigation.

## What it does

1. **Finds the cause.** It replays the outage with every combination of suspect commits and outside conditions. A change is the cause if the failure stops without it. If no commit is to blame, it says so.
2. **Tests the fix.** Each candidate fix goes through the same outage and then a worse one. Doubling the connection pool fixes the checkout outage today and fails when stalls double.
3. **Guards against a repeat.** A solved outage becomes a check that later changes must pass.
4. **Shows its limits.** Every result lists its assumptions, how it compares with the recorded metrics, and the conditions where it stops being true. You can run every replay again and compare fingerprints.

![A change that reads the gateway timeout from the environment, blocked because it would bring the outage back](docs/change-check.png)

## Real outages

Seven well-known outages, rebuilt as small systems from the companies' own reports. Open **Real outages** in the app to switch each part off.

| Outage | What runs | What the replays show |
|---|---|---|
| Cloudflare, Dec 2025 | their published Lua, in Lua 5.1 | Needs the kill switch and an old unchecked read. Same error message as the report. |
| Cloudflare, Nov 2025 | their published SQL | Needs all three parts. Doubling 60 features stays under the limit of 200, so the file must have grown more than the report's numbers suggest. |
| AWS DynamoDB, Oct 2025 | our code, from the report | Needs all three parts, and only within a narrow window of delays. |
| Google Cloud, Jun 2025 | our code, from the report | Missing backoff didn't cause the crash. It kept the largest region down. |
| CrowdStrike, Jul 2024 | our C, from the report | Needs all three parts. The bad read really crashes the process. |
| ChatGPT, Mar 2023 | the real redis-py 4.5.1 | Cancelling 1 request in 1,000 makes about 1 in 15 of the rest fail or return another user's data. |
| Cloudflare, Jul 2019 | their published regular expression | Needs the rule and the missing CPU limit. |

We built these knowing the answer. They test whether the published explanation is enough to cause the failure and which parts matter, not whether we would have found the cause. Each page says what is real, what is ours, and where it doesn't match the report.

```bash
cd backend && uv run python -m app.lab.outages    # needs a C compiler; downloads redis-py, lupa and google-re2
```

## Build a replica from your own service

`capture` reads a git repository and OpenTelemetry traces, and builds the replica, the traffic and the outside conditions from them:

```bash
cd backend
uv run python -m app.lab.capture --repo ../../shop --base v1.4 --traces traces.jsonl.gz --service shop
```

The sample `ticket-sales` incident was made this way. We then ran the real service (FastAPI, httpx and SQLAlchemy) to check the replay:

| Setup | Replay | Real service |
|---|---|---|
| Everything, as it happened | 79.4% fail | 79.5%, then 86.5% |
| Without either commit, or without the slow dependency | 0% | 0% |
| 25% of pricing calls hang * | 0.6 to 0.7% | 0.6% |
| 35% * | 1.8 to 2.1% | 2.3% |
| 40% * | 2.9 to 3.4% | 2.9% |
| 45% * | 48.7 to 57.3% | 56.5% |
| 70% * | 95.0 to 95.9% | 97.3% |

\* Predicted before the real run. Two of the five landed inside the range, and the furthest was 1.4 points outside.

It handles synchronous FastAPI services with GET requests, httpx and SQLAlchemy, and refuses code it can't replay.

## Let your coding agent check its own changes

```bash
claude mcp add incident-agent -- uv run --directory /path/to/IncidentAgent/backend --group mcp python -m app.mcp_server
```

The agent can read a guarded service, check a diff against its old outage, and see why it was blocked. It runs on your machine and calls no model.

## Use it on your own repository


`git bisect` finds one commit. `prove` also finds failures that need two commits, or a commit and a setting:

```bash
cd backend
uv run python -m app.lab.prove --repo ../../shop --good v1.4 --with SLOW_GATEWAY=1 -- pytest -q tests/test_checkout.py
```

It works in a temporary worktree and runs the command you give it, so only use it on code you trust.

To check a change from CI, post the diff to a running server. This needs `LAB_ALLOW_CUSTOM_CODE=true` in production:

```bash
git diff main | jq -Rs '{service: "checkout-service", diff: .}' \
  | curl -s localhost:8000/api/gate -H 'content-type: application/json' -d @- | jq -r .verdict
```

## How it works

```mermaid
flowchart LR
    T[UI, Sentry or GitHub webhook] --> R{Model available?}
    R -- yes --> C[Claude tool loop]
    R -- no --> A[Same steps, no model]
    C & A --> L[Replay lab]
    L --> V[Validator]
    V -- contradicts the replay --> C
    V -- ok --> D[(Diagnosis and evidence)]
    D --> G[Guard for future changes]
```

- **Replays** run the service's actual source, patched with real diffs, in a simulator with its own clock. A 25-minute outage takes well under a second. Every replay of an incident sees the same traffic, so any difference comes from the change.
- **The validator** rejects a diagnosis that names a commit the replay cleared, cites a commit or runbook the tools never returned, or claims high confidence with evidence missing. Claude gets the reason and corrects itself in the same run.
- **Cost:** replays use no model. With a key, a daily budget and hourly limits cap spending, and investigations carry on without the model once they run out. The online demo is set up for Claude Haiku 5.5.

## Evaluation & reliability

`backend/evals/` is an opt-in suite with seven scenarios. It runs the real agent loop against the fixtures:

| Scenario | Kind | What makes it hard |
|---|---|---|
| `checkout-pool-exhaustion` | deploy | distractor 7 min before the culprit and a commit 2 min *after* onset |
| `webhook-secret-rotation` | deploy | harmless logging commit 8 min earlier |
| `sentry-zero-division` | deploy | live-dated incident; fixtures re-anchored on "now" |
| `carrier-api-outage` | non-deploy | downstream outage; one in-window commit to resist blaming |
| `flash-sale-surge` | non-deploy | traffic quadruples; a homepage copy change makes a tempting scapegoat |
| `inventory-missing-metrics` | incomplete evidence | no metrics or traffic data; must not claim high confidence |
| `retries-and-timeout` | deploy | three parts needed; the replica was generated from traces |

It scores **commit accuracy**, **false-positive blame rate** (a commit named on a non-deploy incident), **runbook recall**, **citation faithfulness** (whether the first submission passed grounding), **confidence calibration**, **cost per investigation**, **latency**, and **prompt-cache hit rate**.

Results for Claude Haiku 5.5, three runs of each scenario on 2026-12-25 ([every run](backend/evals/results/latest.md)):

| Metric | Result |
|---|---|
| Commit accuracy | 21/21 |
| False-positive blame (non-deploy) | 0/6 |
| Runbook recall | 15/18 |
| First submission grounded | 21/21 |
| Confidence calibrated (incomplete evidence) | 3/3 |
| Median latency | 14.1 s |
| Mean cost per investigation | $0.003 |

All three runbook misses are `retries-and-timeout`, where the model answered "none". The runbook we expected was written for another service. The scenarios are our own fixtures, and the model sees a replay in all but `inventory-missing-metrics`, so this is not a measure of accuracy on real incidents.

Run it with `uv run python -m evals.run_evals` from `backend/`. It calls the paid API and stops before it passes `--max-cost`, $1 by default.

## Limitations

- The sample services are made up. Five replicas were written and tuned by hand to match their incidents. The sixth was generated from recorded traces, of a small service we wrote and ran ourselves, not of anyone's production.
- `capture` covers one kind of service so far. It doesn't model async handlers, writes, or the load that retries put on a dependency.
- A replay shows what happens in the replica. It is strong evidence about production, not proof.
- The simulator limits what replica code can do, but it is not a security boundary. Running visitors' own code is off in production by default.
- Outside the sample services there is no replica, so the cause is a guess from timing and is labelled that way.
- State lives in one process, so run a single worker.
