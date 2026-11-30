"""In-memory rate limits for the public demo.

Two layers protect the Anthropic bill:

* a per-client sliding window (N model runs per IP per hour), and
* a global daily budget (M model runs per UTC day across everyone).

The per-IP limit is best-effort — client IPs come from proxy headers and can
be shared or spoofed — so the global daily cap is the hard backstop. State is
in-process, which matches the single-instance deploy (see render.yaml).
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime

from fastapi import HTTPException, Request

from .config import settings

_WINDOW_SECONDS = 3600


class SlidingWindowLimiter:
    """At most `limit` hits per key in any rolling window."""

    def __init__(self, window_seconds: int = _WINDOW_SECONDS) -> None:
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, now: float | None = None) -> float | None:
        """Record a hit. Returns None if allowed, else seconds until retry."""
        if limit <= 0:
            return None
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= limit:
                return max(1.0, self.window - (now - hits[0]))
            hits.append(now)
            return None

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


class DailyBudget:
    """A global counter that resets at UTC midnight."""

    def __init__(self) -> None:
        self._day: str | None = None
        self._used = 0
        self._lock = threading.Lock()

    def consume(self, limit: int) -> bool:
        if limit <= 0:
            return True
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        with self._lock:
            if self._day != today:
                self._day, self._used = today, 0
            if self._used >= limit:
                return False
            self._used += 1
            return True

    def reset(self) -> None:
        with self._lock:
            self._day, self._used = None, 0


run_limiter = SlidingWindowLimiter()
mutation_limiter = SlidingWindowLimiter()
daily_runs = DailyBudget()


def client_ip(request: Request) -> str:
    """Best-effort client IP.

    Behind Render's proxy the socket peer is the proxy, so in production we
    read the proxy-set headers. The rightmost X-Forwarded-For entry is the one
    appended by the nearest proxy (clients can only prepend), so prefer it.
    """
    if settings.is_production:
        cf = request.headers.get("cf-connecting-ip")
        if cf:
            return cf.strip()
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def check_run_allowed(request: Request) -> None:
    """Gate a new model run (analysis or postmortem). Raises 429 when over."""
    retry = run_limiter.hit(client_ip(request), settings.runs_per_ip_per_hour)
    if retry is not None:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Rate limit: at most {settings.runs_per_ip_per_hour} agent runs "
                "per hour per visitor. Try again later."
            ),
            headers={"Retry-After": str(int(retry))},
        )
    if not daily_runs.consume(settings.runs_per_day):
        raise HTTPException(
            status_code=429,
            detail="The demo's daily agent-run budget is used up. Try again tomorrow (UTC).",
            headers={"Retry-After": "3600"},
        )


def check_mutation_allowed(request: Request) -> None:
    """FastAPI dependency limiting incident creates / demo resets per IP."""
    retry = mutation_limiter.hit(
        client_ip(request), settings.mutations_per_ip_per_hour
    )
    if retry is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Try again later.",
            headers={"Retry-After": str(int(retry))},
        )


def reset_all() -> None:
    """Clear all limiter state (tests)."""
    run_limiter.reset()
    mutation_limiter.reset()
    daily_runs.reset()
