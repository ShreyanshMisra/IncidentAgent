"""Tests for the GitHub push webhook (POST /webhooks/github).

Covers push → incident creation, the ping/other events, non-default-branch and
deletion filtering, and HMAC signature enforcement when a secret is configured.
"""
import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.tools import DEMO_DATA_DIR


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _push_payload() -> dict:
    return json.loads((DEMO_DATA_DIR / "github-push-sample.json").read_text())


def test_github_push_creates_incident(client):
    resp = client.post(
        "/api/webhooks/github",
        headers={"X-GitHub-Event": "push"},
        json=_push_payload(),
    )
    assert resp.status_code == 201
    data = resp.json()

    assert data["external_id"].startswith("GH-")
    assert data["repo"] == "octocat/Hello-World"
    assert data["service"] == settings.github_service
    assert data["status"] == "open"
    # The offending commit must NOT be leaked into signals — the agent finds it.
    assert not any("553c2077" in s for s in data["signals"])
    assert any("deploy-tripwire" in s for s in data["signals"])


def test_github_ping_is_acknowledged(client):
    resp = client.post(
        "/api/webhooks/github",
        headers={"X-GitHub-Event": "ping"},
        json={"zen": "Keep it logically awesome."},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_github_other_event_ignored(client):
    resp = client.post(
        "/api/webhooks/github",
        headers={"X-GitHub-Event": "issues"},
        json={},
    )
    assert resp.status_code == 200
    assert resp.json()["ignored"] == "issues"


def test_github_non_default_branch_ignored(client):
    payload = _push_payload()
    payload["ref"] = "refs/heads/feature-x"
    resp = client.post(
        "/api/webhooks/github",
        headers={"X-GitHub-Event": "push"},
        json=payload,
    )
    assert resp.status_code == 200
    assert "ignored" in resp.json()


def test_github_branch_deletion_ignored(client):
    payload = _push_payload()
    payload["deleted"] = True
    resp = client.post(
        "/api/webhooks/github",
        headers={"X-GitHub-Event": "push"},
        json=payload,
    )
    assert resp.status_code == 200
    assert "ignored" in resp.json()


def test_github_signature_enforced(client, monkeypatch):
    monkeypatch.setattr(settings, "github_webhook_secret", "s3cret")
    body = json.dumps(_push_payload()).encode()

    # Missing / wrong signature → 401.
    missing = client.post(
        "/api/webhooks/github",
        headers={"X-GitHub-Event": "push", "Content-Type": "application/json"},
        content=body,
    )
    assert missing.status_code == 401

    # Valid signature → 201.
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    ok = client.post(
        "/api/webhooks/github",
        headers={
            "X-GitHub-Event": "push",
            "Content-Type": "application/json",
            "X-Hub-Signature-256": sig,
        },
        content=body,
    )
    assert ok.status_code == 201
