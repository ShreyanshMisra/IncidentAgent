"""Production hardening: docs, webhook secrets, rate limits, reset guard, SPA paths."""
import importlib
import threading

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app import ratelimit, streams
from app.config import settings


@pytest.fixture
def production(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    yield
    monkeypatch.setattr(settings, "environment", "local")


def _reload_main():
    return importlib.reload(main_module)


def test_docs_disabled_in_production(production):
    m = _reload_main()
    try:
        with TestClient(m.app) as c:
            assert c.get("/docs").status_code == 404
            assert c.get("/openapi.json").status_code == 404
            assert c.get("/api/health").status_code == 200
    finally:
        settings.environment = "local"
        _reload_main()


def test_docs_available_locally():
    with TestClient(main_module.app) as c:
        assert c.get("/openapi.json").status_code == 200


@pytest.mark.parametrize("path", ["/api/webhooks/sentry", "/api/webhooks/github"])
def test_webhooks_refuse_without_secret_in_production(production, monkeypatch, path):
    monkeypatch.setattr(settings, "sentry_client_secret", "")
    monkeypatch.setattr(settings, "github_webhook_secret", "")
    with TestClient(main_module.app) as c:
        r = c.post(path, json={}, headers={"X-GitHub-Event": "push"})
        assert r.status_code == 503


def _fake_worker(monkeypatch):
    release = threading.Event()

    def worker(incident_id, run):
        release.wait(timeout=5)

    monkeypatch.setattr(streams, "_analyze_worker", worker)
    return release


def test_new_runs_are_rate_limited_per_client(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "analysis_engine", "claude")
    monkeypatch.setattr(settings, "runs_per_ip_per_hour", 1)
    release = _fake_worker(monkeypatch)
    release.set()  # runs finish immediately
    with TestClient(main_module.app) as c:
        ids = [i["id"] for i in c.get("/api/incidents").json()][:2]
        assert c.get(f"/api/incidents/{ids[0]}/analyze/stream").status_code == 200
        r = c.get(f"/api/incidents/{ids[1]}/analyze/stream")
        assert r.status_code == 429
        assert "Retry-After" in r.headers


def test_daily_budget_is_global(monkeypatch):
    monkeypatch.setattr(settings, "runs_per_day", 2)
    assert ratelimit.daily_runs.consume(2) is True
    assert ratelimit.daily_runs.consume(2) is True
    assert ratelimit.daily_runs.consume(2) is False


def test_sliding_window_expires():
    limiter = ratelimit.SlidingWindowLimiter(window_seconds=10)
    assert limiter.hit("ip", 1, now=0) is None
    assert limiter.hit("ip", 1, now=5) is not None
    assert limiter.hit("ip", 1, now=11) is None


def test_reset_refused_while_run_active(monkeypatch):
    release = _fake_worker(monkeypatch)
    run = streams.get_or_start_run(777777)
    try:
        with TestClient(main_module.app) as c:
            assert c.post("/api/demo/reset").status_code == 409
    finally:
        release.set()
        list(run.subscribe())


def test_static_file_containment(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>spa</html>")
    (dist / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("top secret")
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(dist))
    m = _reload_main()
    try:
        assert m._static_file("favicon.svg") == (dist / "favicon.svg").resolve()
        assert m._static_file("../secret.txt") is None
        assert m._static_file("assets/../../secret.txt") is None
        with TestClient(m.app) as c:
            assert c.get("/favicon.svg").text == "<svg/>"
            assert c.get("/incidents/3").text == "<html>spa</html>"
            r = c.get("/..%2fsecret.txt")
            assert "top secret" not in r.text
            assert c.get("/api/nope").status_code == 404
    finally:
        monkeypatch.delenv("FRONTEND_DIST_DIR")
        _reload_main()
