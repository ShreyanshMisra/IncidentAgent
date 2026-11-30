"""SSE run registry: replay, Last-Event-ID resume, and single execution."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import streams
from app.config import settings
from app.main import app


def _drain(run, after=-1):
    return [item for item in run.subscribe(after=after) if item is not None]


def test_late_subscriber_replays_everything_with_ids():
    run = streams.StreamRun()
    for i in range(3):
        run.emit({"type": "text", "text": str(i)})
    run.finish()
    assert _drain(run) == [(0, {"type": "text", "text": "0"}),
                           (1, {"type": "text", "text": "1"}),
                           (2, {"type": "text", "text": "2"})]


def test_resume_after_last_event_id_skips_seen_events():
    run = streams.StreamRun()
    for i in range(5):
        run.emit({"n": i})
    run.finish()
    assert [eid for eid, _ in _drain(run, after=2)] == [3, 4]


def test_subscriber_follows_live_events():
    run = streams.StreamRun()
    got = []

    def consume():
        got.extend(_drain(run))

    t = threading.Thread(target=consume)
    t.start()
    run.emit({"n": 0})
    run.emit({"n": 1})
    run.finish()
    t.join(timeout=2)
    assert [e for _, e in got] == [{"n": 0}, {"n": 1}]


@pytest.fixture
def fake_worker(monkeypatch):
    """Replace the analysis worker with one that blocks until released."""
    release = threading.Event()
    starts = []

    def worker(incident_id, run):
        starts.append(incident_id)
        run.emit({"type": "start"})
        release.wait(timeout=5)

    monkeypatch.setattr(streams, "_analyze_worker", worker)
    yield starts, release
    release.set()


def test_concurrent_get_or_start_runs_once(fake_worker):
    starts, release = fake_worker
    a = streams.get_or_start_run(424242)
    b = streams.get_or_start_run(424242)
    assert a is b
    release.set()
    _drain(a)
    assert starts == [424242]


def test_before_start_only_runs_for_new_runs(fake_worker):
    _, release = fake_worker
    calls = []
    run = streams.get_or_start_run(515151, before_start=lambda: calls.append(1))
    streams.get_or_start_run(515151, before_start=lambda: calls.append(1))
    assert calls == [1]  # attaching is free
    release.set()
    _drain(run)


def test_any_run_active(fake_worker):
    _, release = fake_worker
    assert streams.any_run_active() is False
    run = streams.get_or_start_run(616161)
    assert streams.any_run_active() is True
    release.set()
    _drain(run)
    for _ in range(50):
        if not streams.any_run_active():
            break
        time.sleep(0.01)
    assert streams.any_run_active() is False


def test_reconnect_after_run_finished_does_not_start_a_new_run(monkeypatch):
    """A Last-Event-ID reconnect for a finished run must not re-bill Claude."""
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")

    def boom(*a, **k):
        raise AssertionError("must not start a new run on reconnect")

    monkeypatch.setattr(streams, "_analyze_worker", boom)
    with TestClient(app) as c:
        incident_id = c.get("/api/incidents").json()[0]["id"]
        r = c.get(
            f"/api/incidents/{incident_id}/analyze/stream",
            headers={"Last-Event-ID": "7"},
        )
        assert r.status_code == 200
        assert '"type": "done"' in r.text
