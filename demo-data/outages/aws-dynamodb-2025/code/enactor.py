"""Applies DNS plans to endpoints. Written from AWS's description, not their code."""

KEEP_GENERATIONS = 5


def apply_latest(plans, dns, endpoints, wait_for_turn):
    """One pass by one enactor: point every endpoint at the newest plan, then tidy up."""
    plan = max(plans)
    for endpoint in endpoints:
        wait_for_turn(endpoint)  # may be blocked by another enactor and have to retry
        if plan <= dns.active[endpoint]:
            continue
        dns.replace(endpoint, plan, plans)
    clean_up(plans, dns, plan)


def clean_up(plans, dns, newest):
    """Delete plans many generations older than the one just applied."""
    for old in [p for p in plans if p < newest - KEEP_GENERATIONS]:
        if old in dns.active.values():
            continue
        del plans[old]
