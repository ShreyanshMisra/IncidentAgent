# Incident Agent

A demo-scale **autonomous incident response agent**. Given a production alert
(simulated, or a real Sentry webhook), it:

1. Pulls the service metrics to pin symptom onset, then identifies the likely
   offending commit by correlating its deploy time with that onset.
2. Retrieves the relevant runbook (local TF-IDF search).
3. Estimates user and dollar impact — with the math shown.
4. Produces a Slack-style advisory post.
5. On resolve, auto-drafts a structured markdown postmortem (streamed live).
