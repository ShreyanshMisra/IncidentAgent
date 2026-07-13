"""In-memory registry of live streaming runs (analysis + postmortem) for SSE.

Design: the work runs once in a worker thread per incident; events are buffered
on the run. Subscribers (SSE connections) replay the buffer from the start and
then follow live. This makes the stream endpoints idempotent — a duplicate
connection (React StrictMode, reconnect) attaches to the existing run instead
of starting a second Claude loop.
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
        self._cond = threading.Condition()

    def emit(self, event: dict) -> None:
        with self._cond:
            self.events.append(event)
            self._cond.notify_all()

    def finish(self) -> None:
        with self._cond:
            self.done = True
            self._cond.notify_all()

    def subscribe(self) -> Iterator[dict | None]:
        """Yield buffered events then follow live. Yields None as a heartbeat."""
        index = 0
        while True:
            with self._cond:
                while len(self.events) <= index and not self.done:
                    if not self._cond.wait(timeout=HEARTBEAT_SECONDS):
                        break  # heartbeat tick
                batch = self.events[index:]
                index += len(batch)
                finished = self.done and index >= len(self.events)
            if batch:
                yield from batch
            elif not finished:
                yield None  # keep the SSE connection alive
            if finished:
                return


def _get_or_start(
    registry: dict[int, StreamRun],
    lock: threading.Lock,
    incident_id: int,
    worker: Callable[[int, StreamRun], None],
) -> StreamRun:
    """Return the live run for this incident, starting one if needed."""
    with lock:
        run = registry.get(incident_id)
        if run is not None and not run.done:
            return run
        run = StreamRun()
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


# --- Analysis runs ---------------------------------------------------------

_analysis_registry: dict[int, StreamRun] = {}
_analysis_lock = threading.Lock()


def _analyze_worker(incident_id: int, run: StreamRun) -> None:
    # Imported here to avoid a circular import at module load.
    from .agent import analyze_incident
    from .db import SessionLocal

    with SessionLocal() as db:
        analyze_incident(incident_id, db, on_event=run.emit)


def get_or_start_run(incident_id: int) -> StreamRun:
    """Return the live analysis run for this incident, starting one if needed."""
    return _get_or_start(
        _analysis_registry, _analysis_lock, incident_id, _analyze_worker
    )


def is_analysis_running(incident_id: int) -> bool:
    """True if an analysis run for this incident is in flight (read-only).

    Unlike get_or_start_run, this never starts a run — it's a passive probe so
    the UI can tell whether to reattach to a live stream after navigating away.
    """
    with _analysis_lock:
        run = _analysis_registry.get(incident_id)
        return run is not None and not run.done


# --- Postmortem runs -------------------------------------------------------

_postmortem_registry: dict[int, StreamRun] = {}
_postmortem_lock = threading.Lock()


def _postmortem_worker(incident_id: int, run: StreamRun) -> None:
    from .agent import generate_postmortem
    from .db import SessionLocal

    with SessionLocal() as db:
        generate_postmortem(incident_id, db, on_event=run.emit)


def get_or_start_postmortem_run(incident_id: int) -> StreamRun:
    """Return the live postmortem run for this incident, starting one if needed."""
    return _get_or_start(
        _postmortem_registry, _postmortem_lock, incident_id, _postmortem_worker
    )


def is_postmortem_running(incident_id: int) -> bool:
    """True if a postmortem run for this incident is in flight (read-only)."""
    with _postmortem_lock:
        run = _postmortem_registry.get(incident_id)
        return run is not None and not run.done
