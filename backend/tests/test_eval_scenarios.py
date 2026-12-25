"""Structural checks on the eval scenarios (no API calls).

Keeps the opt-in eval suite honest as fixtures change: every expected commit
must exist in the fixtures and every expected runbook must exist on disk.
"""
from app import tools
from evals.run_evals import _incident_fields, cost_usd, load_scenarios, within_budget


def test_scenarios_reference_real_fixtures():
    commits = tools._load("commits.json")
    runbooks = {p.name for p in tools.RUNBOOKS_DIR.glob("*.md")}
    scenarios = load_scenarios()
    assert 6 <= len(scenarios) <= 8
    assert sum(s["kind"] != "deploy" for s in scenarios) >= 2
    for s in scenarios:
        fields = _incident_fields(s)
        entry = commits[fields["repo"]]
        hashes = {c["hash"] for c in (entry if isinstance(entry, list) else entry["commits"])}
        for expected in s["expected_commits"]:
            assert expected == "unknown" or expected in hashes, (s["id"], expected)
        assert set(s["expected_runbooks"]) <= runbooks, s["id"]


def test_the_budget_stops_before_it_is_passed():
    assert within_budget([], 1.0) and within_budget([0.4], 1.0)
    assert not within_budget([0.4, 0.3], 0.9)


def test_cost_formula():
    usage = {"input_tokens": 1_000_000, "output_tokens": 0,
             "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    assert cost_usd("claude-sonnet-4-6", usage) == 3.0
    assert cost_usd("some-unknown-model", usage) is None
