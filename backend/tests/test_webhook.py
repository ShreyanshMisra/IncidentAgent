"""Tests for the Sentry webhook parser (POST /webhooks/sentry).

The parser is defensive about payload shape, so we cover the full integration
payload (from the demo fixture), the legacy flat shape, and a near-empty body.
"""
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.tools import DEMO_DATA_DIR


@pytest.fixture(scope="module")
def client():
    # The context manager runs lifespan (schema create + seed) against the
    # throwaway test DB configured in conftest.py.
    with TestClient(app) as c:
        yield c


def test_sentry_webhook_full_integration_payload(client):
    payload = json.loads((DEMO_DATA_DIR / "sentry-webhook-sample.json").read_text())
    resp = client.post("/api/webhooks/sentry", json=payload)
    assert resp.status_code == 201
    data = resp.json()

    assert data["alert"] == "ZeroDivisionError: division by zero"
    assert data["external_id"].startswith("SENTRY-")
    assert data["status"] == "open"

    signals = data["signals"]
    # Culprit, innermost stack frames, and the Sentry URL are all extracted.
    assert any(s.startswith("culprit:") for s in signals)
    assert any("app.py:58" in s for s in signals)
    assert any(s.startswith("sentry:") for s in signals)


def test_sentry_webhook_legacy_flat_shape(client):
    payload = {
        "message": "OperationalError: too many connections",
        "culprit": "db/pool in acquire",
        "url": "https://acme-demo.sentry.io/issues/42/",
        "project_name": "checkout-service",
    }
    resp = client.post("/api/webhooks/sentry", json=payload)
    assert resp.status_code == 201
    data = resp.json()

    assert data["alert"] == "OperationalError: too many connections"
    signals = data["signals"]
    assert any("db/pool in acquire" in s for s in signals)
    assert any(s.startswith("sentry:") for s in signals)


def test_sentry_webhook_empty_payload_falls_back(client):
    resp = client.post("/api/webhooks/sentry", json={})
    assert resp.status_code == 201
    data = resp.json()
    # No fields present → default alert title, no crash.
    assert data["alert"] == "Sentry error"
    assert data["signals"] == []
