# Runbook: Payment Webhook Delivery Failures

**Service:** `payments-webhooks`
**Owner:** Integrations
**Severity guidance:** SEV2 if failure rate > 10% for 10 min.

## Symptoms
- Webhook consumer rejecting deliveries with `InvalidSignature` errors.
- Partner-facing retry queues backing up.
- Merchants report missing payment confirmation events.

## Likely Causes
1. A signing-secret rotation that was not propagated to all consumers.
2. A verification library upgrade with stricter parsing (timestamp skew,
   header casing).
3. Partner-side change to payload format or signature scheme.

## Immediate Mitigation
1. Check recent deploys to `payments-webhooks` for secret or verification
   library changes; roll back if the failure onset matches.
2. If a secret rotation is in flight, temporarily accept both old and new
   secrets (dual-verify window) until all consumers are updated.
3. Pause partner retry storms by returning 503 + Retry-After to shed load.

## Verification
- Delivery failure rate returns below 1%.
- Retry queue depth draining.

## Escalation
- Integrations on-call; loop in the partner's technical contact if the
  signature scheme changed on their side.
