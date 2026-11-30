# Runbook: Post-Deploy Error Spike — Verify & Roll Back

**Service:** `live-checkout`, `broken-checkout`
**Owner:** Checkout Platform
**Severity guidance:** SEV2 if error rate > 2% for 5 min; SEV1 if > 10%.

## Symptoms
- HTTP 5xx rate on the checkout path jumps above baseline within minutes of a
  deploy landing on the default branch.
- The error-rate onset lines up closely with the timestamp of the most recent
  push/commit to the service repository.
- p95 latency may rise if the regression adds a slow or failing call.

## Likely Causes
1. The most recent deploy introduced a regression (unhandled exception, dropped
   timeout, bad validation) that surfaces under production traffic.
2. A config or feature-flag change shipped alongside the deploy.

## Immediate Mitigation
1. Identify the most recent commit to the service repository (see commit
   history) and confirm its timestamp precedes the symptom onset.
2. If the spike correlates with that deploy, **roll back** to the previous
   release: `git revert <sha>` and redeploy, or promote the last-known-good
   image.
3. Announce the rollback in the incident channel and keep the offending commit
   out of the branch until it is fixed and re-reviewed.

## Verification
- 5xx rate returns below 1% within 10 minutes of the rollback.
- p95 latency returns to baseline.
- No further errors attributable to the reverted change.

## Escalation
- Page the Checkout Platform on-call if not mitigated within 15 minutes.
