"""Tools the incident agent can call.

* get_recent_commits — fixture repos (demo-data/commits.json) for the
  deterministic templates; any other repo is read live from the GitHub API.
* search_runbooks — TF-IDF over runbooks/*.md.
* get_service_metrics — simulated time series from demo-data/metrics.json,
  optionally re-anchored on the incident's detection time.
* estimate_impact — arithmetic over demo-data/traffic.json, math shown.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .config import settings
from .timeutil import iso_z, parse_ts

# repo root = backend/app/tools.py -> parents[2]
REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_DATA_DIR = REPO_ROOT / "demo-data"
RUNBOOKS_DIR = REPO_ROOT / "runbooks"
# Incidents generated from a repo and its traces, one folder per service.
CAPTURED_DIR = DEMO_DATA_DIR / "captured"

GITHUB_API = "https://api.github.com"
# Per-file patch excerpt size and how many files to include per commit, so a
# large commit can't flood the model's context.
PATCH_CHARS_PER_FILE = 1500
PATCH_MAX_FILES = 5
# How many of the newest live commits get their changed files + patch fetched.
GITHUB_DETAIL_COMMITS = 5

# Kept as aliases: tests and other modules import these names from here.
_parse_ts = parse_ts
_iso_z = iso_z


def captured(part: str) -> dict:
    """One part of every generated incident, by service (or repo, for commits)."""
    out = {}
    for path in sorted(CAPTURED_DIR.glob("*/capture.json")):
        bundle = json.loads(path.read_text())
        out[bundle["scenario"]["repo"] if part == "commits" else path.parent.name] = bundle[part]
    return out


def _load(name: str) -> dict | list:
    """A fixture file, with the generated incidents added to it."""
    data, part = json.loads((DEMO_DATA_DIR / name).read_text()), name.removesuffix(".json")
    if part in ("commits", "metrics", "traffic"):
        return {**data, **captured(part)}
    if part == "incidents":
        return [*data, *captured("incident").values()]
    return data


def _anchor_delta(reference: datetime, anchor: datetime | None) -> timedelta:
    """Offset that moves a fixture's reference time onto the incident anchor.

    The anchor is floored to the minute so shifted timestamps stay tidy. A
    template run whose detection time equals the reference gets a zero shift,
    so fixture timestamps stay deterministic.
    """
    if anchor is None:
        return timedelta(0)
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=UTC)
    anchor = anchor.replace(second=0, microsecond=0)
    return anchor - reference


# ---------------------------------------------------------------------------
# Tool 1: recent commits
# ---------------------------------------------------------------------------

def fixture_repos() -> list[str]:
    return sorted(_load("commits.json"))


def _fixture_commits(repo: str, anchor: datetime | None) -> list[dict] | None:
    """Commits for a fixture repo, re-anchored when the fixture asks for it."""
    entry = _load("commits.json").get(repo)
    if entry is None:
        return None
    if isinstance(entry, list):
        return entry
    commits = entry["commits"]
    reference = entry.get("reference_time")
    if not reference:
        return commits
    delta = _anchor_delta(parse_ts(reference), anchor)
    if not delta:
        return commits
    return [
        {**c, "timestamp": iso_z(parse_ts(c["timestamp"]) + delta)} for c in commits
    ]


def get_recent_commits(
    repo: str,
    before: datetime,
    window_minutes: int,
    anchor: datetime | None = None,
) -> list[dict] | dict:
    """Commits to `repo` within `window_minutes` before `before`, newest first.

    Each commit carries its changed files and a unified diff (`patch`) so the
    agent can argue whether the change could produce the symptoms.

    Fixture repos (present in commits.json) are served from the fixture so the
    template incidents stay deterministic. Any other repo is treated as a real
    GitHub repository and fetched live via the GitHub API — this is what lets a
    real `git push` be attributed to your actual commit.

    When the window is empty, returns a note pointing at the repo's most
    recent commit so the agent can widen its search instead of concluding
    there were no changes.
    """
    if window_minutes <= 0:
        raise ValueError("window_minutes must be a positive number of minutes.")
    commits = _fixture_commits(repo, anchor)
    if commits is None:
        return _github_recent_commits(repo, before, window_minutes)

    if before.tzinfo is None:
        before = before.replace(tzinfo=UTC)
    start = before - timedelta(minutes=window_minutes)

    in_window = [c for c in commits if start <= parse_ts(c["timestamp"]) <= before]
    in_window.sort(key=lambda c: parse_ts(c["timestamp"]), reverse=True)
    if in_window:
        return in_window

    latest = max(
        (c for c in commits if parse_ts(c["timestamp"]) <= before),
        key=lambda c: parse_ts(c["timestamp"]),
        default=None,
    )
    if latest is None:
        return {"commits": [], "note": f"No commits to {repo} before {iso_z(before)}"}
    return {
        "commits": [],
        "note": (
            f"No commits in the last {window_minutes} minutes. Most recent "
            f"commit to {repo} was {latest['hash']} at {latest['timestamp']}; "
            "widen the window to include it if deploy lag is plausible."
        ),
    }


# --- live GitHub ------------------------------------------------------------

def _github_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    return headers


class _CachedResponse:
    def __init__(self, status_code: int, data, text: str) -> None:
        self.status_code = status_code
        self._data = data
        self.text = text

    def json(self):
        return self._data

    def raise_for_status(self) -> None:  # only 200s are cached
        return None


_gh_cache: dict[tuple, tuple[float, _CachedResponse]] = {}
_gh_cache_lock = threading.Lock()


def clear_github_cache() -> None:
    with _gh_cache_lock:
        _gh_cache.clear()


def _gh_get(client: httpx.Client, url: str, params: dict | None = None):
    """GET with a short TTL cache, so repeated tool calls in one run (and
    re-analyses) don't burn the unauthenticated 60 req/h GitHub limit."""
    key = (url, tuple(sorted((params or {}).items())))
    now = time.monotonic()
    with _gh_cache_lock:
        hit = _gh_cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    resp = client.get(url, params=params)
    if resp.status_code == 200 and settings.github_cache_ttl_seconds > 0:
        cached = _CachedResponse(200, resp.json(), "")
        with _gh_cache_lock:
            _gh_cache[key] = (now + settings.github_cache_ttl_seconds, cached)
    return resp


def _normalize_gh_commit(item: dict) -> dict:
    """Map a GitHub commits-API item to the fixture commit shape.

    `timestamp` is the committer date — when the commit landed on the branch,
    which is what correlates with a deploy. The author date (when the change
    was written, preserved across rebases) is kept alongside for context.
    """
    commit = item.get("commit", {}) or {}
    author = commit.get("author", {}) or {}
    committer = commit.get("committer", {}) or {}

    def _norm(raw: str) -> str:
        try:
            return iso_z(parse_ts(raw)) if raw else raw
        except ValueError:
            return raw

    message = (commit.get("message") or "").splitlines()
    return {
        "hash": (item.get("sha") or "")[:7],
        "author": author.get("email") or author.get("name") or "unknown",
        "timestamp": _norm(committer.get("date") or author.get("date") or ""),
        "author_date": _norm(author.get("date") or ""),
        "message": message[0] if message else "",
        "files_changed": [],
        "patch": "",
    }


def _format_patch(files: list[dict]) -> str:
    """Unified-diff excerpt from a GitHub commit-detail `files` list."""
    parts = []
    for f in files[:PATCH_MAX_FILES]:
        name = f.get("filename", "?")
        patch = f.get("patch") or "(binary or too large to diff)"
        if len(patch) > PATCH_CHARS_PER_FILE:
            patch = patch[:PATCH_CHARS_PER_FILE] + "\n… [truncated]"
        parts.append(f"diff --git a/{name} b/{name}\n{patch}")
    if len(files) > PATCH_MAX_FILES:
        parts.append(f"… {len(files) - PATCH_MAX_FILES} more file(s) not shown")
    return "\n".join(parts)


def _github_recent_commits(
    repo: str, before: datetime, window_minutes: int
) -> list[dict] | dict:
    """Live commits for a real GitHub repo, in the fixture shape.

    Errors (unknown repo, rate limit, network) are raised as ValueError so the
    agent sees them as a tool error and can react, rather than crashing the run.
    """
    if before.tzinfo is None:
        before = before.replace(tzinfo=UTC)
    start = before - timedelta(minutes=window_minutes)

    try:
        with httpx.Client(timeout=10.0, headers=_github_headers()) as client:
            resp = _gh_get(
                client,
                f"{GITHUB_API}/repos/{repo}/commits",
                {"since": iso_z(start), "until": iso_z(before), "per_page": 30},
            )
            if resp.status_code == 404:
                raise ValueError(
                    f"GitHub repo {repo!r} not found (or not accessible without a token)."
                )
            if resp.status_code == 403 and "rate limit" in resp.text.lower():
                raise ValueError(
                    "GitHub API rate limit hit; set GITHUB_TOKEN to raise the limit."
                )
            resp.raise_for_status()
            items = resp.json()

            commits = [_normalize_gh_commit(it) for it in items]
            commits.sort(key=lambda c: parse_ts(c["timestamp"]), reverse=True)

            if not commits:
                return _github_empty_note(client, repo, before, window_minutes)

            # Enrich the newest few commits with changed files + diff excerpts.
            for commit in commits[:GITHUB_DETAIL_COMMITS]:
                try:
                    detail = _gh_get(
                        client, f"{GITHUB_API}/repos/{repo}/commits/{commit['hash']}"
                    )
                    detail.raise_for_status()
                    files = detail.json().get("files", []) or []
                    commit["files_changed"] = [f.get("filename", "?") for f in files]
                    commit["patch"] = _format_patch(files)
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
        resp = _gh_get(
            client,
            f"{GITHUB_API}/repos/{repo}/commits",
            {"until": iso_z(before), "per_page": 1},
        )
        resp.raise_for_status()
        items = resp.json()
    except httpx.HTTPError:
        items = []
    if not items:
        return {"commits": [], "note": f"No commits to {repo} before {iso_z(before)}"}
    latest = _normalize_gh_commit(items[0])
    return {
        "commits": [],
        "note": (
            f"No commits in the last {window_minutes} minutes. Most recent "
            f"commit to {repo} was {latest['hash']} at {latest['timestamp']}; "
            "widen the window to include it if deploy lag is plausible."
        ),
    }


# ---------------------------------------------------------------------------
# Tool 2: runbook search (TF-IDF, no extra dependencies)
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[a-z0-9]+")
_SERVICE_LINE_RE = re.compile(r"^\*\*Service:\*\*(.*)$", re.MULTILINE)
SERVICE_MATCH_BOOST = 1.5


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def _idf(docs: list[list[str]]) -> dict[str, float]:
    n = len(docs)
    df: Counter[str] = Counter()
    for tokens in docs:
        df.update(set(tokens))
    return {term: math.log((1 + n) / (1 + count)) + 1 for term, count in df.items()}


def _tf_idf(tokens: list[str], idf: dict[str, float]) -> dict[str, float]:
    tf = Counter(tokens)
    total = len(tokens) or 1
    # Terms absent from the corpus can't match anything; drop them.
    return {t: (c / total) * idf[t] for t, c in tf.items() if t in idf}


def _cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(w * b[t] for t, w in a.items() if t in b)
    norm_a = math.sqrt(sum(w * w for w in a.values()))
    norm_b = math.sqrt(sum(w * w for w in b.values()))
    return dot / (norm_a * norm_b) if norm_a and norm_b else 0.0


def runbook_services(text: str) -> set[str]:
    """Services a runbook declares in its "**Service:** `a`, `b`" header."""
    match = _SERVICE_LINE_RE.search(text)
    return set(re.findall(r"`([^`]+)`", match.group(1))) if match else set()


def search_runbooks(query: str, service: str, top_k: int = 2) -> list[dict]:
    """TF-IDF search over runbooks/*.md, boosted when the runbook's declared
    service exactly matches the affected service.

    Query and documents are weighted with the same corpus IDF, so generic
    words ("service", "error") don't drown out the distinctive ones.
    """
    paths = sorted(RUNBOOKS_DIR.glob("*.md"))
    if not paths:
        return []
    texts = [p.read_text() for p in paths]
    doc_tokens = [_tokenize(t) for t in texts]
    idf = _idf(doc_tokens)
    doc_vectors = [_tf_idf(tokens, idf) for tokens in doc_tokens]
    query_vec = _tf_idf(_tokenize(query), idf)

    scored = []
    for path, text, vec in zip(paths, texts, doc_vectors, strict=True):
        score = _cosine(query_vec, vec)
        matched = service in runbook_services(text)
        if matched:
            score *= SERVICE_MATCH_BOOST
        scored.append((score, matched, path, text))
    scored.sort(key=lambda item: item[0], reverse=True)

    return [
        {
            "runbook": path.name,
            "score": round(score, 4),
            "service_match": matched,
            "content": text,
        }
        for score, matched, path, text in scored[:top_k]
        if score > 0
    ]


# ---------------------------------------------------------------------------
# Tool 3: service metrics (error rate / latency / traffic time series)
# ---------------------------------------------------------------------------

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
        anchor = anchor.replace(tzinfo=UTC)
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
        "window": f"{iso_z(start)}/{iso_z(end)}",
        "interval_seconds": interval_seconds,
        "series": series,
        "baseline": baseline,
    }


def _shift_fixed_profile(profile: dict, anchor: datetime | None) -> dict:
    """Move a fixed-window profile so its reference_time lands on `anchor`."""
    delta = _anchor_delta(parse_ts(profile["reference_time"]), anchor)
    if not delta:
        return profile
    start_str, _, end_str = profile["window"].partition("/")
    window = f"{iso_z(parse_ts(start_str) + delta)}/{iso_z(parse_ts(end_str) + delta)}"
    return {**profile, "window": window}


def known_services() -> dict[str, dict]:
    """Which services have simulated metrics / traffic fixtures."""
    metrics = _load("metrics.json")
    traffic = _load("traffic.json")
    return {
        name: {"has_metrics": name in metrics, "has_traffic": name in traffic}
        for name in sorted(set(metrics) | set(traffic))
    }


def onset_level(baseline_error: float) -> float:
    """The error rate that counts as "well above baseline".

    3x baseline, but at least 1 percentage point over, so a low baseline (0.4%)
    doesn't flag on ordinary noise.
    """
    return max(baseline_error * 3, baseline_error + 1.0)


def get_service_metrics(service: str, anchor: datetime | None = None) -> dict:
    """Error-rate / latency / traffic time series around the incident window.

    Returns per-interval points with computed timestamps, plus a `symptom_onset`
    marker: the first interval where the error rate crosses well above baseline.
    That lets the agent pin *when* symptoms began and correlate it with a deploy
    timestamp, rather than trusting the (often later) alert-detection time.

    Profiles with a fixed "window" and no anchor are returned as-is (the demo
    templates). Profiles marked "anchor": "incident" follow the incident's
    detection time: a fixed window with a reference_time is shifted onto it
    (a Sentry-triggered broken-checkout incident), and a template with a
    "spike" is synthesized around it (a GitHub-push live-checkout incident).
    """
    metrics_by_service = _load("metrics.json")
    profile = metrics_by_service.get(service)
    if profile is None:
        known = ", ".join(sorted(metrics_by_service))
        raise ValueError(f"No metrics for service {service!r}. Known services: {known}")

    if profile.get("anchor") == "incident":
        if "window" in profile and "reference_time" in profile:
            profile = _shift_fixed_profile(profile, anchor)
        else:
            profile = _synthesize_anchored_profile(
                profile, anchor or datetime.now(UTC)
            )

    start_str, _, _end = profile["window"].partition("/")
    start = parse_ts(start_str)
    interval = timedelta(seconds=profile["interval_seconds"])
    series = profile["series"]
    error_series = series.get("error_rate_pct", [])

    baseline = profile.get("baseline", {})
    baseline_error = baseline.get("error_rate_pct", 0.0)
    onset_threshold = onset_level(baseline_error)

    points: list[dict] = []
    symptom_onset: dict | None = None
    for i in range(len(error_series)):
        timestamp = iso_z(start + i * interval)
        point = {"timestamp": timestamp}
        for metric, values in series.items():
            if i < len(values):
                point[metric] = values[i]
        points.append(point)
        if symptom_onset is None and error_series[i] > onset_threshold:
            symptom_onset = {"timestamp": timestamp, "error_rate_pct": error_series[i]}

    return {
        "service": service,
        "interval_seconds": profile["interval_seconds"],
        "baseline": baseline,
        "points": points,
        "symptom_onset": symptom_onset,
    }


# ---------------------------------------------------------------------------
# Tool 4: impact estimate
# ---------------------------------------------------------------------------

MAX_IMPACT_WINDOW_MINUTES = 24 * 60


def estimate_impact(
    service: str,
    error_rate: float,
    baseline_error_rate: float,
    window_minutes: int,
) -> dict:
    """Estimate affected users, failed requests, and dollar impact, math shown.

    Rates are fractions (0.124 for 12.4%), not the percentages that
    get_service_metrics reports as error_rate_pct.
    """
    for name, value in (("error_rate", error_rate), ("baseline_error_rate", baseline_error_rate)):
        if not 0 <= value <= 1:
            raise ValueError(
                f"{name}={value} is out of range: pass a fraction between 0 and 1 "
                f"(e.g. 12.4% -> 0.124). get_service_metrics reports error_rate_pct "
                "in percent, so divide it by 100."
            )
    if not 0 < window_minutes <= MAX_IMPACT_WINDOW_MINUTES:
        raise ValueError(
            f"window_minutes={window_minutes} is invalid: pass the incident "
            f"duration in minutes, between 1 and {MAX_IMPACT_WINDOW_MINUTES}."
        )

    traffic = _load("traffic.json")
    profile = traffic.get(service)
    if profile is None:
        known = ", ".join(sorted(traffic))
        raise ValueError(f"Unknown service {service!r}. Known services: {known}")

    rpm = profile["requests_per_minute"]
    upm = profile["unique_users_per_minute"]
    conversion = profile["conversion_rate"]
    aov = profile["average_order_value_usd"]
    event_label = profile.get("event_label", "requests")

    excess_rate = max(error_rate - baseline_error_rate, 0.0)
    total_requests = rpm * window_minutes
    failed_requests = round(total_requests * excess_rate)
    # Users who hit at least one excess failure during the window.
    affected_users = round(upm * window_minutes * excess_rate)
    # Revenue at risk: affected users who would have converted to an order.
    # (Conversion is a per-user rate, so it applies to users, not requests.)
    lost_orders = affected_users * conversion
    est_dollar_impact = round(lost_orders * aov, 2)

    math_lines = {
        "excess_error_rate": f"{error_rate} - {baseline_error_rate} = {excess_rate:.4f}",
        "total_requests": f"{rpm} req/min * {window_minutes} min = {total_requests:,.0f}",
        "failed_requests": (
            f"{total_requests:,.0f} * {excess_rate:.4f} = {failed_requests:,} failed {event_label}"
        ),
        "affected_users": (
            f"{upm} users/min * {window_minutes} min * {excess_rate:.4f} = {affected_users:,}"
        ),
        "estimated_dollar_impact": (
            f"{affected_users:,} affected users * {conversion} conversion "
            f"* ${aov} AOV = ${est_dollar_impact:,.2f}"
        ),
    }
    result = {
        "service": service,
        "window_minutes": window_minutes,
        "assumptions": profile,
        "math": math_lines,
        "failed_requests": failed_requests,
        "failed_event_label": event_label,
        "affected_users": affected_users,
        "estimated_dollar_impact_usd": est_dollar_impact,
    }
    if upm == 0 and conversion == 0:
        result["note"] = (
            f"No direct end users or orders on this path; impact is measured in "
            f"failed {event_label}, not dollars."
        )
    return result
