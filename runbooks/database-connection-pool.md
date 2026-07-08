# Runbook: Database Connection Pool Exhaustion

**Applies to:** any service using the shared `app-db` Postgres cluster
**Owner:** Data Infrastructure
**Severity guidance:** SEV2 when pool saturation > 90% for 5 min.

## Symptoms
- `QueuePool limit of size N overflow` errors in application logs.
- Requests hang then time out; latency climbs across multiple endpoints.
- Postgres `active` connections near `max_connections`.

## Likely Causes
1. A code change that opens connections without releasing them (leaked sessions).
2. A missing/removed connection timeout allowing long-held connections.
3. Traffic surge exceeding provisioned pool size.

## Immediate Mitigation
1. Correlate onset with recent deploys to services on `app-db`.
2. If a specific deploy leaked connections, **roll it back**.
3. Temporarily raise pool size / `max_overflow` as a stopgap only.
4. Kill idle-in-transaction sessions older than 5 minutes.

## Verification
- Active connection count returns to baseline.
- No new `QueuePool limit` errors for 10 minutes.

## Escalation
- Page Data Infrastructure on-call if saturation persists after rollback.
