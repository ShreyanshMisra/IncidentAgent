# Runbook: Downstream Dependency Outage (Carrier / Third-Party API)

**Service:** `shipping-quotes`
**Owner:** Fulfillment Platform
**Severity guidance:** SEV2 if quote error rate > 5% for 5 min; SEV1 if checkout is blocked.

## Symptoms
- Errors and latency rise together on endpoints that call a third-party API.
- Client logs show upstream 502/503/504 or connect/read timeouts.
- Request volume is flat — the load did not change, the dependency did.
- No correlated deploy: recent commits don't touch the failing call path.

## Likely Causes
1. Provider-side outage or degradation (check their status page).
2. Expired credentials / revoked API key on the provider side.
3. Network path issue (DNS, egress NAT, TLS certificate rotation).

## Diagnosis
1. Compare our error rate with the upstream error metric
   (`upstream_carrier_api_error_pct`). If they move together, the cause is upstream.
2. Check the provider's status page and incident feed.
3. Confirm no deploy touched the client, credentials, or timeouts. Do not roll
   back an unrelated deploy — it costs time and fixes nothing.

## Mitigation
1. Open the circuit breaker for the failing provider:
   `flagctl set shipping.carrier_rates.breaker open`.
2. Serve cached / table rates so checkout can proceed:
   `flagctl set shipping.fallback_rates on`.
3. Lower the client timeout to 1.5s so threads aren't held on a dead upstream.
4. Post a customer-facing status update if checkout conversion drops.
5. Contact the provider's support with request IDs and timestamps.

## Verification
- Our error rate returns to baseline while the breaker is open.
- When the provider recovers, close the breaker gradually (10% → 50% → 100%).
