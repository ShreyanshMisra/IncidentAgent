# Incident Agent

FastAPI in `backend/`, React in `frontend/`, shipped as one container.

## Checks

- Backend, from `backend/`: `uv run ruff check .`, `uv run pytest -q`. Tests use a scripted fake Claude client, so they need no key.
- Frontend, from `frontend/`: `npm run lint -- --max-warnings 0`, `npm run build`.
- `uv run python -m evals.run_evals` calls the paid API. Ask first.

## What the code doesn't show

- Stay on `claude-sonnet-4-6` unless asked. The online demo uses `claude-haiku-5-5` (`render.yaml`). Most newer models reject a forced `tool_choice`, which `supports_forced_tool_choice` in `agent.py` handles.
- Run one worker. The run registry and rate limits live in memory.
- In production the webhooks return 503 until `GITHUB_WEBHOOK_SECRET` and `SENTRY_CLIENT_SECRET` are set.
- `backend/app/lab/` replays incidents in a simulator. After changing `app/lab/runtime/`, `demo-data/replicas/`, or the commit and metrics fixtures, run `uv run python -m app.lab.experiment` to rebuild the bundled results. It makes no API calls. Then run `python demo-data/recorded/compare.py`, which feeds the `ticket-sales` page.
- After changing `demo-data/outages/` or `app/lab/runtime/`, run `uv run python -m app.lab.outages`. `cloudflare-2019` times real CPU work, so keep the machine quiet.
