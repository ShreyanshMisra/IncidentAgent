# Runbook: Checkout API Timeouts

**Service:** `checkout-service`
**Owner:** Payments Platform
**Severity guidance:** SEV2 if p95 > 2s for 5 min; SEV1 if checkout success rate < 90%.

## Symptoms
- p95/p99 latency spike on `/api/checkout` without a matching traffic spike.
- Upstream load balancer 504s.
- Timeout errors calling `payments-gateway` or the payments database.

## Likely Causes
1. A deploy that changed HTTP client configuration (timeouts, retries, pooling).
2. Slow queries after a schema or index change.
3. Payments gateway degradation (check their status page).

## Immediate Mitigation
1. Compare latency onset against the deploy timeline; roll back the most
   recent `checkout-service` deploy if correlated.
2. If the gateway is degraded, enable `checkout_fallback` to use the cached
   authorization path and queue captures for later.
3. Shed load: enable the waiting-room feature flag if saturation continues.

## Verification
- p95 back under 400ms and 504s stop within 10 minutes.

## Escalation
- Payments Platform on-call, then #inc-payments channel if >15 min.
