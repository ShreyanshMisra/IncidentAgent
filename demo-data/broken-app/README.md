# broken-checkout

A tiny, intentionally buggy Flask service used to demo the incident agent
against a **real** error, stack trace, and Sentry webhook — instead of only
canned fixtures.

**The bug:** the "express checkout fast path" (fixture commit `9f8e7d6`)
removed cart quantity validation, so `qty: 0` reaches the per-line
unit-economics division → `ZeroDivisionError`. Unknown SKUs raise `KeyError`.

## Run it

```bash
cd demo-data/broken-app
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python app.py            # serves on http://127.0.0.1:5001
```

Happy path:

```bash
curl -s -X POST localhost:5001/checkout \
  -H 'Content-Type: application/json' \
  -d '{"items":[{"sku":"widget","qty":2}]}'
```

Trigger the bug (500 + traceback):

```bash
curl -s -X POST localhost:5001/checkout \
  -H 'Content-Type: application/json' \
  -d '{"items":[{"sku":"widget","qty":0}]}'
```

## Wire it to Sentry (real pipeline demo)

1. Create a **Python / Flask** project at sentry.io and copy its DSN.
2. Run the app with the DSN:
   ```bash
   SENTRY_DSN='https://...@...ingest.sentry.io/...' python app.py
   ```
3. Trigger the bug (curl above) — the ZeroDivisionError appears in Sentry
   with the full stack trace.
4. Point Sentry at the incident agent:
   - Expose the backend publicly (e.g. `ngrok http 8000`).
   - In Sentry: **Settings → Integrations → Webhooks**, set the URL to
     `https://<your-ngrok-host>/api/webhooks/sentry`, then add an alert rule
     ("A new issue is created" → notify via Webhooks). If the backend has
     `SENTRY_CLIENT_SECRET` set, the request must carry a valid
     `sentry-hook-signature` — Sentry adds this automatically.
5. Trigger the bug again → Sentry fires the webhook → the agent backend
   creates an incident (service `broken-checkout`, repo
   `acme/broken-checkout`) with the error title and stack frames as signals.
   Analyze it from the UI as usual — the fixtures contain matching commits
   (the offending `9f8e7d6`) and traffic data for the impact estimate.

## No Sentry account? Simulate the webhook

```bash
curl -s -X POST localhost:8000/api/webhooks/sentry \
  -H 'Content-Type: application/json' \
  -d @../sentry-webhook-sample.json
```

This creates the same incident from a captured sample payload.
