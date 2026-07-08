"""Tests for the demo passcode gate (require_passcode dependency)."""
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app


@pytest.fixture
def passcode(monkeypatch):
    monkeypatch.setattr(settings, "demo_passcode", "let-me-in")
    return "let-me-in"


def test_open_when_no_passcode_configured():
    # Default settings.demo_passcode == "" → gate disabled (local-dev default).
    with TestClient(app) as c:
        assert c.get("/api/health").json()["passcode_required"] is False
        assert c.post("/api/demo/reset").status_code == 200


def test_health_reports_passcode_required(passcode):
    with TestClient(app) as c:
        assert c.get("/api/health").json()["passcode_required"] is True


def test_protected_endpoint_rejects_without_passcode(passcode):
    with TestClient(app) as c:
        assert c.post("/api/demo/reset").status_code == 401


def test_protected_endpoint_accepts_header(passcode):
    with TestClient(app) as c:
        r = c.post("/api/demo/reset", headers={"X-Demo-Passcode": passcode})
        assert r.status_code == 200


def test_protected_endpoint_accepts_query_param(passcode):
    # EventSource can't set headers, so the query-param path must also work.
    with TestClient(app) as c:
        assert c.post(f"/api/demo/reset?passcode={passcode}").status_code == 200


def test_wrong_passcode_rejected(passcode):
    with TestClient(app) as c:
        r = c.post("/api/demo/reset", headers={"X-Demo-Passcode": "nope"})
        assert r.status_code == 401


def test_read_only_endpoints_stay_open(passcode):
    # Browsing incidents shouldn't require the passcode — only the money/mutating
    # endpoints do.
    with TestClient(app) as c:
        assert c.get("/api/incidents").status_code == 200
        assert c.get("/api/templates").status_code == 200
