"""Unit tests for the agent's tools (all backed by demo-data fixtures)."""
from datetime import datetime, timezone

import httpx
import pytest

from app import tools


# --- fakes for the live GitHub commits path --------------------------------

class _FakeResp:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = [] if json_data is None else json_data
        self.text = text

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("err", request=None, response=None)


class _FakeClient:
    """Stands in for httpx.Client: list vs. detail vs. latest by params/url."""

    def __init__(self, list_items, latest_items=None, detail_files=None,
                 list_status=200, list_text=""):
        self.list_items = list_items
        self.latest_items = latest_items or []
        self.detail_files = detail_files or []
        self.list_status = list_status
        self.list_text = list_text

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url, params=None):
        params = params or {}
        if "/commits/" in url:  # per-commit detail fetch
            return _FakeResp(json_data={"files": [
                {"filename": f} for f in self.detail_files
            ]})
        if params.get("per_page") == 1:  # empty-window "latest" lookup
            return _FakeResp(json_data=self.latest_items)
        return _FakeResp(
            status_code=self.list_status,
            json_data=self.list_items,
            text=self.list_text,
        )


def _gh_item(sha, ts, message="Add express checkout fast path"):
    return {
        "sha": sha,
        "commit": {
            "author": {"email": "dev@example.com", "name": "dev", "date": ts},
            "committer": {"date": ts},
            "message": f"{message}\n\nlonger body here",
        },
    }


def _patch_client(monkeypatch, client):
    monkeypatch.setattr(tools.httpx, "Client", lambda *a, **k: client)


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


def test_fixture_repo_never_hits_github(monkeypatch):
    # If a fixture repo accidentally hit the network, this would blow up.
    def _boom(*a, **k):
        raise AssertionError("fixture repo must not call the GitHub API")

    monkeypatch.setattr(tools.httpx, "Client", _boom)
    before = datetime(2026, 7, 7, 14, 5, tzinfo=timezone.utc)
    commits = tools.get_recent_commits(
        "acme/checkout-service", before=before, window_minutes=360
    )
    assert commits[0]["hash"] == "a1b2c3d"


# --- get_recent_commits: live GitHub path ----------------------------------

def test_recent_commits_live_github_normalizes_shape(monkeypatch):
    _patch_client(
        monkeypatch,
        _FakeClient(
            list_items=[_gh_item("553c2077f0edc3d5", "2026-07-13T18:32:10Z")],
            detail_files=["app.py"],
        ),
    )
    before = datetime(2026, 7, 13, 18, 40, tzinfo=timezone.utc)
    commits = tools.get_recent_commits(
        "someorg/live-repo", before=before, window_minutes=30
    )
    assert isinstance(commits, list) and len(commits) == 1
    c = commits[0]
    assert c["hash"] == "553c207"  # short sha
    assert c["message"] == "Add express checkout fast path"  # first line only
    assert c["timestamp"] == "2026-07-13T18:32:10Z"
    assert c["files_changed"] == ["app.py"]


def test_recent_commits_live_github_empty_window_note(monkeypatch):
    _patch_client(
        monkeypatch,
        _FakeClient(
            list_items=[],  # nothing in the window
            latest_items=[_gh_item("abc1234def", "2026-07-13T10:00:00Z")],
        ),
    )
    before = datetime(2026, 7, 13, 18, 40, tzinfo=timezone.utc)
    result = tools.get_recent_commits(
        "someorg/live-repo", before=before, window_minutes=5
    )
    assert isinstance(result, dict)
    assert result["commits"] == []
    assert "abc1234" in result["note"]


def test_recent_commits_live_github_404_raises(monkeypatch):
    _patch_client(
        monkeypatch,
        _FakeClient(list_items=[], list_status=404, list_text="Not Found"),
    )
    before = datetime(2026, 7, 13, 18, 40, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match="not found"):
        tools.get_recent_commits("someorg/nope", before=before, window_minutes=30)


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


def test_anchored_metrics_onset_lands_at_anchor():
    anchor = datetime(2026, 7, 13, 18, 32, tzinfo=timezone.utc)
    result = tools.get_service_metrics("live-checkout", anchor=anchor)
    assert result["symptom_onset"] is not None
    # Onset is the first spike point, synthesized exactly at the anchor.
    assert result["symptom_onset"]["timestamp"] == "2026-07-13T18:32:00Z"
    # Baseline points all precede the anchor and stay below the spike.
    first = result["points"][0]["timestamp"]
    assert first < "2026-07-13T18:32:00Z"
    assert result["points"][0]["error_rate_pct"] < 1.5


def test_anchored_metrics_defaults_to_now_without_anchor():
    # No anchor → synthesized around now; onset must still be detected.
    result = tools.get_service_metrics("live-checkout")
    assert result["symptom_onset"] is not None


def test_absolute_profile_ignores_anchor():
    passed = datetime(2020, 1, 1, tzinfo=timezone.utc)
    r1 = tools.get_service_metrics("checkout-service")
    r2 = tools.get_service_metrics("checkout-service", anchor=passed)
    assert (
        r1["symptom_onset"]["timestamp"]
        == r2["symptom_onset"]["timestamp"]
        == "2026-07-07T14:00:00Z"
    )
