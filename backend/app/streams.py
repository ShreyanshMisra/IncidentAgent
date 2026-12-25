"""In-memory registry of live streaming runs (analysis + postmortem) for SSE.

This is the only execution path for model runs. The work runs once in a
worker thread per incident; each worker opens its own DB session (sessions
are never shared across threads). Events are buffered on the run with
monotonic ids, and subscribers (SSE connections) replay the buffer and then
follow live. That makes the stream endpoints idempotent — a duplicate
connection (React StrictMode, a reconnect) attaches to the existing run
instead of starting a second Claude loop — and a reconnect that sends
Last-Event-ID resumes after the last event it saw instead of from the top.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 10


class StreamRun:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.done = False
        # Chosen when the run starts: "claude" or "replay" (no model).
        self.engine = "claude"
        self._cond = threading.Condition()

    def emit(self, event: dict) -> None:
        with self._cond:
            self.events.append(event)
            self._cond.notify_all()

    def finish(self) -> None:
        with self._cond:
            self.done = True
            self._cond.notify_all()

    def subscribe(self, after: int = -1) -> Iterator[tuple[int, dict] | None]:
        """Yield (id, event) for events with id > `after`, then follow live.

        An event's id is its index in the buffer. Yields None as a heartbeat.
        """
        index = max(after + 1, 0)
        while True:
            with self._cond:
                while len(self.events) <= index and not self.done:
                    if not self._cond.wait(timeout=HEARTBEAT_SECONDS):
                        break  # heartbeat tick
                batch = self.events[index:]
                first = index
                index += len(batch)
                finished = self.done and index >= len(self.events)
            if batch:
                yield from enumerate(batch, start=first)
            elif not finished:
                yield None  # keep the SSE connection alive
            if finished:
                return


def _get_or_start(
    registry: dict[int, StreamRun],
    lock: threading.Lock,
    incident_id: int,
    worker: Callable[[int, StreamRun], None],
    before_start: Callable[[], str] | None = None,
) -> StreamRun:
    """Return the live run for this incident, starting one if needed.

    `before_start` runs (under the lock) only when a new run is about to
    start, and returns the engine to use. It is the hook for rate limiting, so
    attaching to an in-flight run is always free. If it raises, no run starts.
    """
    with lock:
        run = registry.get(incident_id)
        if run is not None and not run.done:
            return run
        engine = before_start() if before_start is not None else "claude"
        run = StreamRun()
        run.engine = engine
        registry[incident_id] = run

    thread = threading.Thread(
        target=_run_wrapped,
        args=(registry, lock, incident_id, run, worker),
        daemon=True,
    )
    thread.start()
    return run


def _run_wrapped(
    registry: dict[int, StreamRun],
    lock: threading.Lock,
    incident_id: int,
    run: StreamRun,
    worker: Callable[[int, StreamRun], None],
) -> None:
    try:
        worker(incident_id, run)
        run.emit({"type": "done"})
    except Exception as exc:  # surface to the stream, not the connection
        logger.exception("Streaming run failed for incident %s", incident_id)
        run.emit({"type": "error", "message": str(exc)})
    finally:
        run.finish()
        with lock:
            if registry.get(incident_id) is run:
                del registry[incident_id]


def _is_running(registry: dict[int, StreamRun], lock: threading.Lock, incident_id: int) -> bool:
    with lock:
        run = registry.get(incident_id)
        return run is not None and not run.done


# --- Analysis runs ---------------------------------------------------------

_analysis_registry: dict[int, StreamRun] = {}
_analysis_lock = threading.Lock()


def _analyze_worker(incident_id: int, run: StreamRun) -> None:
    # Imported here to avoid a circular import at module load.
    from .agent import analyze_incident
    from .db import SessionLocal

    with SessionLocal() as db:
        analyze_incident(incident_id, db, on_event=run.emit, engine=run.engine)


def get_or_start_run(
    incident_id: int, before_start: Callable[[], str] | None = None
) -> StreamRun:
    """Return the live analysis run for this incident, starting one if needed."""
    return _get_or_start(
        _analysis_registry, _analysis_lock, incident_id, _analyze_worker, before_start
    )


def is_analysis_running(incident_id: int) -> bool:
    """True if an analysis run for this incident is in flight (read-only).

    Unlike get_or_start_run, this never starts a run — it's a passive probe so
    the UI can tell whether to reattach to a live stream after navigating away.
    """
    return _is_running(_analysis_registry, _analysis_lock, incident_id)


# --- Postmortem runs -------------------------------------------------------

_postmortem_registry: dict[int, StreamRun] = {}
_postmortem_lock = threading.Lock()


def _postmortem_worker(incident_id: int, run: StreamRun) -> None:
    from .agent import generate_postmortem
    from .db import SessionLocal

    with SessionLocal() as db:
        generate_postmortem(incident_id, db, on_event=run.emit, engine=run.engine)


def get_or_start_postmortem_run(
    incident_id: int, before_start: Callable[[], str] | None = None
) -> StreamRun:
    """Return the live postmortem run for this incident, starting one if needed."""
    return _get_or_start(
        _postmortem_registry, _postmortem_lock, incident_id, _postmortem_worker, before_start
    )


def is_postmortem_running(incident_id: int) -> bool:
    """True if a postmortem run for this incident is in flight (read-only)."""
    return _is_running(_postmortem_registry, _postmortem_lock, incident_id)


# --- Replay re-runs --------------------------------------------------------

_rerun_registry: dict[int, StreamRun] = {}
_rerun_lock = threading.Lock()


def _rerun_worker(incident_id: int, run: StreamRun) -> None:
    from .db import SessionLocal
    from .lab import experiment
    from .models import Incident

    with SessionLocal() as db:
        service = db.get(Incident, incident_id).service
    before = experiment.get(service)["receipt"]
    after = experiment.run(service, run.emit)["receipt"]
    run.emit({"type": "rerun", "matches": before["hash"] == after["hash"],
              "expected": before["hash"], "got": after["hash"]})


def get_or_start_rerun(incident_id: int, before_start: Callable[[], str] | None = None) -> StreamRun:
    """Run the incident's whole experiment again and compare receipts."""
    return _get_or_start(_rerun_registry, _rerun_lock, incident_id, _rerun_worker, before_start)


def is_rerun_running(incident_id: int) -> bool:
    return _is_running(_rerun_registry, _rerun_lock, incident_id)


def any_run_active() -> bool:
    """True if any analysis or postmortem worker is still running."""
    with _analysis_lock:
        if any(not r.done for r in _analysis_registry.values()):
            return True
    with _postmortem_lock:
        return any(not r.done for r in _postmortem_registry.values())
