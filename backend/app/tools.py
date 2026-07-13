"""Tools the incident agent can call.

Each tool is a real Python function backed by fixture data in demo-data/ and
runbooks/ — no live GitHub/Slack integration in the demo.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from .config import settings

# repo root = backend/app/tools.py -> parents[2]
REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DATA_DIR = REPO_ROOT / "demo-data"
RUNBOOKS_DIR = REPO_ROOT / "runbooks"

GITHUB_API = "https://api.github.com"


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ---------------------------------------------------------------------------
# Tool 1: recent commits
# ---------------------------------------------------------------------------

def get_recent_commits(
    repo: str, before: datetime, window_minutes: int
) -> list[dict] | dict:
    """Commits to `repo` within `window_minutes` before `before`, newest first.

    Fixture repos (present in commits.json) are served from the fixture so the
    template incidents stay deterministic. Any other repo is treated as a real
    GitHub repository and fetched live via the GitHub API — this is what lets a
    real `git push` be attributed to your actual commit.

    When the window is empty, returns a note pointing at the repo's most
    recent commit so the caller (the agent) can widen its search instead of
    concluding there were no changes.
    """
    commits_by_repo = json.loads((DEMO_DATA_DIR / "commits.json").read_text())
    commits = commits_by_repo.get(repo)
    if commits is None:
        # Not a fixture repo — treat it as a live GitHub repository.
        return _github_recent_commits(repo, before, window_minutes)

    if before.tzinfo is None:
        before = before.replace(tzinfo=timezone.utc)
    start = before - timedelta(minutes=window_minutes)

    in_window = [
        c for c in commits if start <= _parse_ts(c["timestamp"]) <= before
    ]
    in_window.sort(key=lambda c: _parse_ts(c["timestamp"]), reverse=True)
    if in_window:
        return in_window

    latest = max(
        (c for c in commits if _parse_ts(c["timestamp"]) <= before),
        key=lambda c: _parse_ts(c["timestamp"]),
        default=None,
    )
    if latest is None:
        return {"commits": [], "note": f"No commits to {repo} before {before.isoformat()}"}
    return {
        "commits": [],
        "note": (
            f"No commits in the last {window_minutes} minutes. Most recent "
            f"commit to {repo} was {latest['hash']} at {latest['timestamp']} — "
            "widen the window to include it if deploy lag is plausible."
        ),
    }


def _github_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    return headers


def _normalize_gh_commit(item: dict) -> dict:
    """Map a GitHub commits-API item to the fixture commit shape."""
    commit = item.get("commit", {})
    author = commit.get("author", {}) or {}
    raw_ts = author.get("date") or commit.get("committer", {}).get("date", "")
    # Normalize to the trailing-Z UTC form the rest of the code expects.
    timestamp = raw_ts
    if raw_ts:
        try:
            timestamp = _iso_z(_parse_ts(raw_ts))
        except ValueError:
            timestamp = raw_ts
    message = (commit.get("message") or "").splitlines()
    return {
        "hash": (item.get("sha") or "")[:7],
        "author": author.get("email") or author.get("name") or "unknown",
        "timestamp": timestamp,
        "message": message[0] if message else "",
        "files_changed": [],
    }


def _github_recent_commits(
    repo: str, before: datetime, window_minutes: int
) -> list[dict] | dict:
    """Live commits for a real GitHub repo, in the fixture shape.

    Errors (unknown repo, rate limit, network) are raised as ValueError so the
    agent sees them as a tool error and can react, rather than crashing the run.
    """
    if before.tzinfo is None:
        before = before.replace(tzinfo=timezone.utc)
    start = before - timedelta(minutes=window_minutes)

    try:
        with httpx.Client(timeout=10.0, headers=_github_headers()) as client:
            resp = client.get(
                f"{GITHUB_API}/repos/{repo}/commits",
                params={
                    "since": _iso_z(start),
                    "until": _iso_z(before),
                    "per_page": 30,
                },
            )
            if resp.status_code == 404:
                raise ValueError(
                    f"GitHub repo {repo!r} not found (or not accessible without a token)."
                )
            if resp.status_code == 403 and "rate limit" in resp.text.lower():
                raise ValueError(
                    "GitHub API rate limit hit — set GITHUB_TOKEN to raise the limit."
                )
            resp.raise_for_status()
            items = resp.json()

            commits = [_normalize_gh_commit(it) for it in items]
            commits.sort(key=lambda c: _parse_ts(c["timestamp"]), reverse=True)

            if not commits:
                return _github_empty_note(client, repo, before, window_minutes)

            # Enrich the newest few commits with their changed files, so the
            # agent can argue that the change could produce the symptoms.
            for commit in commits[:5]:
                try:
                    detail = client.get(
                        f"{GITHUB_API}/repos/{repo}/commits/{commit['hash']}"
                    )
                    detail.raise_for_status()
                    commit["files_changed"] = [
                        f.get("filename", "?") for f in detail.json().get("files", [])
                    ]
                except httpx.HTTPError:
                    pass  # detail is best-effort; the commit still stands
            return commits
    except ValueError:
        raise
    except httpx.HTTPError as exc:
        raise ValueError(f"GitHub API error fetching commits for {repo}: {exc}") from exc


def _github_empty_note(
    client: httpx.Client, repo: str, before: datetime, window_minutes: int
) -> dict:
    """Empty-window note that names the repo's most recent prior commit."""
    try:
        resp = client.get(
            f"{GITHUB_API}/repos/{repo}/commits",
            params={"until": _iso_z(before), "per_page": 1},
        )
        resp.raise_for_status()
        items = resp.json()
    except httpx.HTTPError:
        items = []
    if not items:
        return {"commits": [], "note": f"No commits to {repo} before {before.isoformat()}"}
    latest = _normalize_gh_commit(items[0])
    return {
        "commits": [],
        "note": (
            f"No commits in the last {window_minutes} minutes. Most recent "
            f"commit to {repo} was {latest['hash']} at {latest['timestamp']} — "
            "widen the window to include it if deploy lag is plausible."
        ),
    }


# ---------------------------------------------------------------------------
# Tool 2: runbook search (TF-IDF, no extra dependencies)
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def _tf_idf_vectors(docs: list[list[str]]) -> list[dict[str, float]]:
    n = len(docs)
    df: Counter[str] = Counter()
    for tokens in docs:
        df.update(set(tokens))
    vectors = []
    for tokens in docs:
        tf = Counter(tokens)
        total = len(tokens) or 1
        vectors.append(
            {
                term: (count / total) * math.log((1 + n) / (1 + df[term]) + 1)
                for term, count in tf.items()
            }
        )
    return vectors


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(w * b[t] for t, w in a.items() if t in b)
    norm_a = math.sqrt(sum(w * w for w in a.values()))
    norm_b = math.sqrt(sum(w * w for w in b.values()))
    return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0


def search_runbooks(query: str, service: str, top_k: int = 2) -> list[dict]:
    """TF-IDF search over runbooks/*.md, lightly boosted by service name match."""
    paths = sorted(RUNBOOKS_DIR.glob("*.md"))
    if not paths:
        return []
    texts = [p.read_text() for p in paths]
    doc_vectors = _tf_idf_vectors([_tokenize(t) for t in texts])
    # Score the query against document vectors built from the corpus idf.
    query_tokens = _tokenize(f"{query} {service}")
    query_tf = Counter(query_tokens)
    total = len(query_tokens) or 1
    query_vec = {t: c / total for t, c in query_tf.items()}

    scored = []
    service_tokens = set(_tokenize(service))
    for path, text, vec in zip(paths, texts, doc_vectors):
        score = _cosine(query_vec, vec)
        if service_tokens & set(_tokenize(text)):
            score *= 1.25  # small boost when the runbook mentions the service
        scored.append((score, path, text))
    scored.sort(key=lambda item: item[0], reverse=True)

    return [
        {"runbook": path.name, "score": round(score, 4), "content": text}
        for score, path, text in scored[:top_k]
        if score > 0
    ]


# ---------------------------------------------------------------------------
# Tool 3: service metrics (error rate / latency / traffic time series)
# ---------------------------------------------------------------------------

def _iso_z(dt: datetime) -> str:
    """ISO 8601 with a trailing Z (metrics timestamps are always UTC)."""
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _deterministic_jitter(seed: str, index: int, amplitude: float) -> float:
    """Small reproducible +/- offset, so synthesized baselines look real."""
    digest = hashlib.md5(f"{seed}-{index}".encode()).hexdigest()
    unit = (int(digest[:8], 16) % 1000) / 1000  # 0..1
    return (unit - 0.5) * 2 * amplitude


# Relative jitter amplitude per metric for synthesized baseline points.
_JITTER_REL = {"error_rate_pct": 0.2}
_DEFAULT_JITTER_REL = 0.05


def _synthesize_anchored_profile(template: dict, anchor: datetime) -> dict:
    """Build a concrete metrics profile around `anchor` from an anchored template.

    The series is `baseline_minutes` of jittered baseline ending at `anchor`,
    followed by the template's `spike` values starting at `anchor` — so symptom
    onset lands exactly at the incident's detection time, moments after the
    pushed commit.
    """
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=timezone.utc)
    interval_seconds = template["interval_seconds"]
    interval = timedelta(seconds=interval_seconds)
    baseline_count = max(
        1, round(template.get("baseline_minutes", 25) * 60 / interval_seconds)
    )
    baseline = template["baseline"]
    spike = template["spike"]
    spike_len = len(spike.get("error_rate_pct", []))

    start = anchor - baseline_count * interval

    series: dict[str, list] = {}
    for metric, base_value in baseline.items():
        amplitude = base_value * _JITTER_REL.get(metric, _DEFAULT_JITTER_REL)
        is_int = isinstance(base_value, int)
        baseline_points = []
        for i in range(baseline_count):
            value = base_value + _deterministic_jitter(metric, i, amplitude)
            baseline_points.append(round(value) if is_int else round(value, 1))
        spike_points = spike.get(metric, [base_value] * spike_len)
        series[metric] = baseline_points + list(spike_points)

    end = start + (baseline_count + spike_len) * interval
    return {
        "window": f"{_iso_z(start)}/{_iso_z(end)}",
        "interval_seconds": interval_seconds,
        "series": series,
        "baseline": baseline,
        "notes": template.get("notes"),
    }


def get_service_metrics(service: str, anchor: datetime | None = None) -> dict:
    """Error-rate / latency / traffic time series around the incident window.

    Returns per-interval points with computed timestamps, plus a `symptom_onset`
    marker: the first interval where the error rate crosses well above baseline.
    That lets the agent pin *when* symptoms began and correlate it with a deploy
    timestamp, rather than trusting the (often later) alert-detection time.

    Profiles with a fixed "window" are returned as-is (the demo templates, whose
    commits/metrics are anchored to July 7). Profiles marked "anchor": "incident"
    are synthesized at call time around `anchor` (the incident's detection time),
    so a live GitHub-triggered incident gets a symptom onset that lands right
    after the pushed commit — keeping the agent's timing argument clean.
    """
    metrics_by_service = json.loads((DEMO_DATA_DIR / "metrics.json").read_text())
    profile = metrics_by_service.get(service)
    if profile is None:
        known = ", ".join(sorted(metrics_by_service))
        raise ValueError(f"No metrics for service {service!r}. Known services: {known}")

    if profile.get("anchor") == "incident":
        profile = _synthesize_anchored_profile(profile, anchor or datetime.now(timezone.utc))

    start_str, _, _end = profile["window"].partition("/")
    start = _parse_ts(start_str)
    interval = timedelta(seconds=profile["interval_seconds"])
    series = profile["series"]
    error_series = series.get("error_rate_pct", [])

    baseline = profile.get("baseline", {})
    baseline_error = baseline.get("error_rate_pct", 0.0)
    # "Well above baseline" = 3x baseline, but at least 1 percentage point over,
    # so a low baseline (0.4%) doesn't flag on ordinary noise.
    onset_threshold = max(baseline_error * 3, baseline_error + 1.0)

    points: list[dict] = []
    symptom_onset: dict | None = None
    for i in range(len(error_series)):
        timestamp = _iso_z(start + i * interval)
        point = {"timestamp": timestamp}
        for metric, values in series.items():
            if i < len(values):
                point[metric] = values[i]
        points.append(point)
        if symptom_onset is None and error_series[i] > onset_threshold:
            symptom_onset = {
                "timestamp": timestamp,
                "error_rate_pct": error_series[i],
            }

    return {
        "service": service,
        "interval_seconds": profile["interval_seconds"],
        "baseline": baseline,
        "points": points,
        "symptom_onset": symptom_onset,
        "notes": profile.get("notes"),
    }


# ---------------------------------------------------------------------------
# Tool 4: impact estimate
# ---------------------------------------------------------------------------

def estimate_impact(
    service: str,
    error_rate: float,
    baseline_error_rate: float,
    window_minutes: int,
) -> dict:
    """Estimate affected users and dollar impact, with the math shown."""
    traffic = json.loads((DEMO_DATA_DIR / "traffic.json").read_text())
    profile = traffic.get(service)
    if profile is None:
        known = ", ".join(sorted(traffic))
        raise ValueError(f"Unknown service {service!r}. Known services: {known}")

    rpm = profile["requests_per_minute"]
    upm = profile["unique_users_per_minute"]
    conversion = profile["conversion_rate"]
    aov = profile["average_order_value_usd"]

    excess_rate = max(error_rate - baseline_error_rate, 0.0)
    total_requests = rpm * window_minutes
    failed_requests = total_requests * excess_rate
    # Users affected in proportion to the excess failure rate.
    affected_users = round(upm * window_minutes * excess_rate)
    # Revenue at risk: failed requests that would have converted to an order.
    est_dollar_impact = round(failed_requests * conversion * aov, 2)

    return {
        "service": service,
        "window_minutes": window_minutes,
        "assumptions": profile,
        "math": {
            "excess_error_rate": f"{error_rate} - {baseline_error_rate} = {excess_rate:.4f}",
            "total_requests": f"{rpm} req/min * {window_minutes} min = {total_requests:,.0f}",
            "failed_requests": f"{total_requests:,.0f} * {excess_rate:.4f} = {failed_requests:,.0f}",
            "affected_users": f"{upm} users/min * {window_minutes} min * {excess_rate:.4f} = {affected_users:,}",
            "estimated_dollar_impact": (
                f"{failed_requests:,.0f} failed requests * {conversion} conversion "
                f"* ${aov} AOV = ${est_dollar_impact:,.2f}"
            ),
        },
        "affected_users": affected_users,
        "estimated_dollar_impact_usd": est_dollar_impact,
    }
