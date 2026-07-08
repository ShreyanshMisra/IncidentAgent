"""Unit tests for the agent's tools (all backed by demo-data fixtures)."""
from datetime import datetime, timezone

import pytest

from app import tools


# --- get_recent_commits ----------------------------------------------------

def test_recent_commits_returns_in_window_newest_first():
    before = datetime(2026, 7, 7, 14, 5, tzinfo=timezone.utc)
    commits = tools.get_recent_commits(
        "acme/checkout-service", before=before, window_minutes=360
    )
    assert isinstance(commits, list)
    assert commits, "expected commits in the 6h window before detection"
    # Newest first.
    timestamps = [tools._parse_ts(c["timestamp"]) for c in commits]
    assert timestamps == sorted(timestamps, reverse=True)
    # The offending deploy is the most recent one.
    assert commits[0]["hash"] == "a1b2c3d"


def test_recent_commits_empty_window_points_at_latest():
    before = datetime(2026, 7, 7, 14, 5, tzinfo=timezone.utc)
    result = tools.get_recent_commits(
        "acme/checkout-service", before=before, window_minutes=1
    )
    # Empty window returns a dict note (not a list) that names the latest commit.
    assert isinstance(result, dict)
    assert result["commits"] == []
    assert "a1b2c3d" in result["note"]


def test_recent_commits_unknown_repo_raises():
    before = datetime(2026, 7, 7, 14, 5, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="Unknown repo"):
        tools.get_recent_commits("acme/nope", before=before, window_minutes=60)


# --- search_runbooks -------------------------------------------------------

def test_search_runbooks_matches_relevant_runbook():
    results = tools.search_runbooks(
        query="elevated 5xx errors and connection pool exhaustion on checkout",
        service="checkout-service",
    )
    assert results, "expected at least one matching runbook"
    names = [r["runbook"] for r in results]
    # A checkout/pool runbook should surface for these symptoms.
    assert any("checkout" in n or "pool" in n for n in names)
    # Scores are sorted descending and positive.
    scores = [r["score"] for r in results]
    assert scores == sorted(scores, reverse=True)
    assert all(s > 0 for s in scores)


# --- estimate_impact -------------------------------------------------------

def test_estimate_impact_math():
    result = tools.estimate_impact(
        service="checkout-service",
        error_rate=0.124,
        baseline_error_rate=0.004,
        window_minutes=30,
    )
    # excess rate = 0.124 - 0.004 = 0.12
    # affected users = 400 users/min * 30 min * 0.12 = 1440
    assert result["affected_users"] == 1440
    # failed requests = 1810 * 30 * 0.12 = 6516
    # dollars = 6516 * 0.055 * 86.5 = 31000.17
    assert result["estimated_dollar_impact_usd"] == pytest.approx(31000.17, abs=0.5)
    assert "excess_error_rate" in result["math"]


def test_estimate_impact_unknown_service_raises():
    with pytest.raises(ValueError, match="Unknown service"):
        tools.estimate_impact(
            service="ghost-service",
            error_rate=0.1,
            baseline_error_rate=0.01,
            window_minutes=10,
        )


# --- get_service_metrics ---------------------------------------------------

@pytest.mark.parametrize(
    "service,onset_ts",
    [
        ("checkout-service", "2026-07-07T14:00:00Z"),
        ("payments-webhooks", "2026-07-07T09:35:00Z"),
        ("broken-checkout", "2026-07-07T12:35:00Z"),
    ],
)
def test_service_metrics_onset_aligns_with_deploy(service, onset_ts):
    result = tools.get_service_metrics(service)
    assert result["symptom_onset"] is not None
    assert result["symptom_onset"]["timestamp"] == onset_ts
    # Points carry computed timestamps and the error series.
    assert result["points"], "expected time-series points"
    assert all("timestamp" in p for p in result["points"])
    assert all("error_rate_pct" in p for p in result["points"])


def test_service_metrics_unknown_service_raises():
    with pytest.raises(ValueError, match="No metrics for service"):
        tools.get_service_metrics("ghost-service")
