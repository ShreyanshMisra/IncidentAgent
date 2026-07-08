"""Tools the incident agent can call.

Each tool is a real Python function backed by fixture data in demo-data/ and
runbooks/ — no live GitHub/Slack integration in the demo.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

# repo root = backend/app/tools.py -> parents[2]
REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DATA_DIR = REPO_ROOT / "demo-data"
RUNBOOKS_DIR = REPO_ROOT / "runbooks"


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ---------------------------------------------------------------------------
# Tool 1: recent commits
# ---------------------------------------------------------------------------

def get_recent_commits(
    repo: str, before: datetime, window_minutes: int
) -> list[dict] | dict:
    """Commits to `repo` within `window_minutes` before `before`, newest first.

    When the window is empty, returns a note pointing at the repo's most
    recent commit so the caller (the agent) can widen its search instead of
    concluding there were no changes.
    """
    commits_by_repo = json.loads((DEMO_DATA_DIR / "commits.json").read_text())
    commits = commits_by_repo.get(repo)
    if commits is None:
        known = ", ".join(sorted(commits_by_repo))
        raise ValueError(f"Unknown repo {repo!r}. Known repos: {known}")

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


def get_service_metrics(service: str) -> dict:
    """Error-rate / latency / traffic time series around the incident window.

    Returns per-interval points with computed timestamps, plus a `symptom_onset`
    marker: the first interval where the error rate crosses well above baseline.
    That lets the agent pin *when* symptoms began and correlate it with a deploy
    timestamp, rather than trusting the (often later) alert-detection time.
    """
    metrics_by_service = json.loads((DEMO_DATA_DIR / "metrics.json").read_text())
    profile = metrics_by_service.get(service)
    if profile is None:
        known = ", ".join(sorted(metrics_by_service))
        raise ValueError(f"No metrics for service {service!r}. Known services: {known}")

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
