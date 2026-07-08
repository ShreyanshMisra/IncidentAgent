# Runbook: Checkout Service — Elevated 5xx Rate

**Service:** `checkout-service`
**Owner:** Payments Platform
**Severity guidance:** SEV2 if error rate > 2% for 5 min; SEV1 if > 10%.

## Symptoms
- Spike in HTTP 500/503 from `/api/checkout` and `/api/checkout/confirm`.
- Rising p95 latency on the checkout path.
- Downstream `payments-gateway` timeout logs.

## Likely Causes
1. A recent deploy introduced a regression in the payment authorization call.
2. Connection pool exhaustion against the payments database.
3. Expired or misconfigured credentials for the payments gateway.

## Immediate Mitigation
1. Identify the most recent deploy to `checkout-service` (see commit history).
2. If the spike correlates with a deploy, **roll back** to the previous release.
3. If rollback is not possible, enable the `checkout_fallback` feature flag to
   route to the cached authorization path.

## Verification
- 5xx rate returns below 1% within 10 minutes.
- p95 latency returns to baseline (< 400ms).

## Escalation
- Page the Payments Platform on-call if not mitigated within 15 minutes.
