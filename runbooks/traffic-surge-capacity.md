# Runbook: Traffic Surge / Capacity Saturation

**Service:** `storefront-api`
**Owner:** Web Platform
**Severity guidance:** SEV2 if 5xx > 2% for 5 min under elevated load; SEV1 if > 10%.

## Symptoms
- `requests_per_min` jumps well above baseline (marketing send, flash sale, bot traffic).
- CPU near 100% on serving pods; autoscaler adding replicas.
- Ingress returns 503 "no healthy upstream" while new pods warm up.
- Errors track load: they rise and fall with request volume.

## Likely Causes
1. Planned marketing event (email blast, flash sale) without pre-scaling.
2. Autoscaler min replicas too low or scale-up too slow for the ramp.
3. Bot or scraper traffic.

## Diagnosis
1. Confirm volume is the driver: compare `requests_per_min` to baseline at onset.
2. Check the marketing calendar and recent campaign sends.
3. Inspect user agents / source IPs for bot patterns.
4. Code changes are unlikely to be the cause unless they touch hot paths.
   A content or styling change does not explain a load-driven error spike.

## Mitigation
1. Pre-scale: `kubectl scale deploy/storefront-api --replicas=30`.
2. Raise HPA `minReplicas` for the duration of the event.
3. Enable the CDN full-page cache for anonymous traffic:
   `flagctl set storefront.edge_cache on`.
4. Rate-limit or block abusive clients at the edge if bots are involved.

## Verification
- 5xx back under 0.5% and p95 latency under 300ms at the elevated volume.
- Add pre-scaling to the campaign launch checklist.
