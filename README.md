# Incident Agent

An autonomous incident-response agent. Given a production alert, Claude pins down when the symptoms began, reads the recent commits and their diffs, and names the deploy that caused it. It also says so when no deploy did. Every claim is checked against what the tools actually returned, and the full evidence trail is stored next to the diagnosis.

![Diagnosis for INC-2026-0714](docs/diagnosis.png)

<details>
<summary>Evidence panel: metrics with onset and deploy markers, candidate commits with diffs, cited runbook, impact math, raw tool trace</summary>

![Evidence panel](docs/evidence-panel.png)

</details>

## What it does

1. Pins symptom onset from the service's metrics instead of from the (later) alert time.
2. It attributes the cause of production incidents. It reads recent commits with their diffs and names one only if it landed before onset and its change explains the symptoms. Harmless commits near onset, such as copy changes, logging, or flags that default off, are rejected. A commit that landed after onset is rejected by the validator outright. For outages with no deploy behind them (a downstream API outage, a traffic surge) it answers `unknown` instead of blaming an innocent commit.
3. It cites a runbook by searching the team's runbooks (TF-IDF, boosted by the service each runbook declares) then cites the one the mitigation comes from.
4. Estimates impact with the metrics shown: affected users, failed requests or events, and revenue at risk.
5. Posts a Slack-style advisory delivered to Slack if `SLACK_WEBHOOK_URL` is set.
6. Upon resolve, drafts a blameless postmortem which is streamed live.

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


## Limitations

- Metrics, traffic, and fixture commits are simulated; there is no real observability backend.
- Runbook retrieval is TF-IDF, not semantic search. It works for a small, well-labeled corpus.
- The grounding validator checks *citations* (commit, runbook, timing, missing evidence), not the prose. A grounded citation can still come with a wrong argument, which is why the evidence is shown alongside it.
- State lives in one process (SQLite, run registry, rate limits), so the app can't scale horizontally as written.
- Per-IP limits use proxy headers and are best-effort; the global daily budget is the hard cap.
