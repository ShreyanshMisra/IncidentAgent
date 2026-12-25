"""Checks every API request against policy. Written from Google's description, not their code."""


def load_policies(rows):
    return {row["project"]: row for row in rows}


def allowed(request, policies):
    policy = policies.get(request.project)
    if policy is None or policy["blocked"]:
        return False
    return request.cost <= policy["max_request_cost"]
