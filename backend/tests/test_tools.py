"""Unit tests for the agent's tools (all backed by demo-data fixtures)."""
from datetime import UTC, datetime, timedelta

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
    before = datetime(2026, 7, 7, 14, 5, tzinfo=UTC)
    commits = tools.get_recent_commits(
        "acme/checkout-service", before=before, window_minutes=360
    )
    assert isinstance(commits, list)
    assert commits, "expected commits in the 6h window before detection"
    # Newest first.
    timestamps = [tools._parse_ts(c["timestamp"]) for c in commits]
    assert timestamps == sorted(timestamps, reverse=True)
    hashes = [c["hash"] for c in commits]
    # The newest commit is a post-onset distractor; the culprit is next.
    assert hashes[:3] == ["7d1e0f3", "a1b2c3d", "5b6c7d8"]
    # Every fixture commit carries a unified diff.
    assert all(c["patch"].startswith("diff --git") for c in commits)


def test_recent_commits_empty_window_points_at_latest():
    before = datetime(2026, 7, 7, 14, 5, tzinfo=UTC)
    result = tools.get_recent_commits(
        "acme/checkout-service", before=before, window_minutes=1
    )
    # Empty window returns a dict note (not a list) that names the latest commit.
    assert isinstance(result, dict)
    assert result["commits"] == []
    assert "7d1e0f3" in result["note"]


def test_fixture_repo_never_hits_github(monkeypatch):
    # If a fixture repo accidentally hit the network, this would blow up.
    def _boom(*a, **k):
        raise AssertionError("fixture repo must not call the GitHub API")

    monkeypatch.setattr(tools.httpx, "Client", _boom)
    before = datetime(2026, 7, 7, 14, 5, tzinfo=UTC)
    commits = tools.get_recent_commits(
        "acme/checkout-service", before=before, window_minutes=360
    )
    assert "a1b2c3d" in [c["hash"] for c in commits]


# --- get_recent_commits: live GitHub path ----------------------------------

def test_recent_commits_live_github_normalizes_shape(monkeypatch):
    _patch_client(
        monkeypatch,
        _FakeClient(
            list_items=[_gh_item("553c2077f0edc3d5", "2026-07-13T18:32:10Z")],
            detail_files=["app.py"],
        ),
    )
    before = datetime(2026, 7, 13, 18, 40, tzinfo=UTC)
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
    before = datetime(2026, 7, 13, 18, 40, tzinfo=UTC)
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
    before = datetime(2026, 7, 13, 18, 40, tzinfo=UTC)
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
    assert result["failed_requests"] == 6516
    # dollars = affected users * conversion * AOV = 1440 * 0.055 * 86.5
    assert result["estimated_dollar_impact_usd"] == pytest.approx(6850.80, abs=0.01)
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
    anchor = datetime(2026, 7, 13, 18, 32, tzinfo=UTC)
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
    passed = datetime(2020, 1, 1, tzinfo=UTC)
    r1 = tools.get_service_metrics("checkout-service")
    r2 = tools.get_service_metrics("checkout-service", anchor=passed)
    assert (
        r1["symptom_onset"]["timestamp"]
        == r2["symptom_onset"]["timestamp"]
        == "2026-07-07T14:00:00Z"
    )


# --- contracts added with the hardening pass --------------------------------

def test_metrics_never_include_root_cause_notes():
    for service in tools.known_services():
        if tools.known_services()[service]["has_metrics"]:
            assert "notes" not in tools.get_service_metrics(service)


@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"error_rate": 12.4, "baseline_error_rate": 0.004, "window_minutes": 5}, "fraction"),
        ({"error_rate": 0.1, "baseline_error_rate": -0.1, "window_minutes": 5}, "fraction"),
        ({"error_rate": 0.1, "baseline_error_rate": 0.01, "window_minutes": 0}, "window_minutes"),
        ({"error_rate": 0.1, "baseline_error_rate": 0.01, "window_minutes": -5}, "window_minutes"),
    ],
)
def test_estimate_impact_rejects_bad_inputs(kwargs, match):
    with pytest.raises(ValueError, match=match):
        tools.estimate_impact(service="checkout-service", **kwargs)


def test_estimate_impact_counts_failed_events_for_machine_traffic():
    result = tools.estimate_impact("payments-webhooks", 0.34, 0.012, 15)
    # 950 req/min * 15 min * 0.328 = 4674 failed partner deliveries
    assert result["failed_requests"] == 4674
    assert result["failed_event_label"] == "partner webhook deliveries"
    assert result["estimated_dollar_impact_usd"] == 0
    assert "not dollars" in result["note"]


def test_runbook_search_prefers_declared_service():
    results = tools.search_runbooks("upstream 503 timeouts", "shipping-quotes", top_k=3)
    assert results[0]["runbook"] == "downstream-dependency-outage.md"
    assert results[0]["service_match"] is True


def test_runbook_query_is_idf_weighted():
    # In the query vector, a word every runbook contains ("service") must weigh
    # less than a distinctive one ("signature"), even at equal frequency.
    paths = sorted(tools.RUNBOOKS_DIR.glob("*.md"))
    idf = tools._idf([tools._tokenize(p.read_text()) for p in paths])
    vec = tools._tf_idf(tools._tokenize("service signature"), idf)
    assert vec["signature"] > vec["service"]
    top = tools.search_runbooks("signature secret rotation", "nonexistent-service")
    assert top[0]["runbook"] == "payment-webhook-failures.md"


def test_broken_checkout_reanchors_on_live_incident():
    anchor = datetime(2026, 11, 30, 15, 7, 33, tzinfo=UTC)
    metrics = tools.get_service_metrics("broken-checkout", anchor=anchor)
    # Fixture onset is 20 min before its reference time; same offset from anchor.
    assert metrics["symptom_onset"]["timestamp"] == "2026-11-30T14:47:00Z"
    commits = tools.get_recent_commits(
        "acme/broken-checkout", before=anchor, window_minutes=60, anchor=anchor
    )
    assert commits[0]["hash"] == "9f8e7d6"
    assert commits[0]["timestamp"] == "2026-11-30T14:42:00Z"  # 5 min before onset


def test_broken_checkout_is_deterministic_at_reference_time():
    reference = datetime(2026, 7, 7, 12, 55, tzinfo=UTC)
    metrics = tools.get_service_metrics("broken-checkout", anchor=reference)
    assert metrics["symptom_onset"]["timestamp"] == "2026-07-07T12:35:00Z"


def test_checkout_metrics_end_at_detection_time():
    points = tools.get_service_metrics("checkout-service")["points"]
    assert points[-1]["timestamp"] == "2026-07-07T14:05:00Z"
    assert points[-1]["p95_latency_ms"] == 4200  # matches the alert signal


@pytest.mark.parametrize(
    "service,repo,detected",
    [
        ("shipping-quotes", "acme/shipping-quotes", datetime(2026, 7, 8, 16, 20, tzinfo=UTC)),
        ("storefront-api", "acme/storefront-api", datetime(2026, 7, 9, 18, 15, tzinfo=UTC)),
    ],
)
def test_non_deploy_fixtures_have_no_commit_near_onset(service, repo, detected):
    onset = tools._parse_ts(tools.get_service_metrics(service)["symptom_onset"]["timestamp"])
    commits = tools.get_recent_commits(repo, before=detected, window_minutes=360)
    commits = commits if isinstance(commits, list) else []
    assert all(onset - tools._parse_ts(c["timestamp"]) >= timedelta(minutes=30) for c in commits)


def test_github_prefers_committer_date_and_includes_patch(monkeypatch):
    item = _gh_item("553c2077f0edc3d5", "2026-07-13T18:32:10Z")
    item["commit"]["author"]["date"] = "2026-07-10T09:00:00Z"  # rebased later
    client = _FakeClient(list_items=[item], detail_files=["app.py"])
    client.get = _with_patch(client.get)
    _patch_client(monkeypatch, client)
    before = datetime(2026, 7, 13, 18, 40, tzinfo=UTC)
    c = tools.get_recent_commits("someorg/live-repo", before=before, window_minutes=30)[0]
    assert c["timestamp"] == "2026-07-13T18:32:10Z"
    assert c["author_date"] == "2026-07-10T09:00:00Z"
    assert c["patch"].startswith("diff --git a/app.py b/app.py\n@@")


def test_github_patch_is_truncated():
    files = [{"filename": "big.py", "patch": "+x\n" * 2000}]
    patch = tools._format_patch(files)
    assert len(patch) < tools.PATCH_CHARS_PER_FILE + 100
    assert patch.endswith("[truncated]")


def test_github_responses_are_cached(monkeypatch):
    calls = []
    client = _FakeClient(list_items=[_gh_item("abcdef1234", "2026-07-13T18:32:10Z")])
    original = client.get

    def counting(url, params=None):
        calls.append(url)
        return original(url, params=params)

    client.get = counting
    _patch_client(monkeypatch, client)
    before = datetime(2026, 7, 13, 18, 40, tzinfo=UTC)
    tools.get_recent_commits("someorg/live-repo", before=before, window_minutes=30)
    first = len(calls)
    tools.get_recent_commits("someorg/live-repo", before=before, window_minutes=30)
    assert len(calls) == first  # second call served from cache


def _with_patch(get):
    def wrapped(url, params=None):
        resp = get(url, params=params)
        if "/commits/" in url:
            for f in resp._json["files"]:
                f["patch"] = "@@ -1 +1 @@\n-old\n+new"
        return resp

    return wrapped
