"""Investigating with no model, and choosing between the two engines."""
import pytest
from fastapi.testclient import TestClient

from app import agent, ratelimit, streams
from app.config import settings
from app.main import app


@pytest.fixture
def client(monkeypatch):
    def no_model():
        raise AssertionError("the replay engine must not call a model")

    monkeypatch.setattr(agent, "get_client", no_model)
    with TestClient(app) as c:
        c.post("/api/demo/reset")
        yield c


def _incident(client, service):
    found = [i for i in client.get("/api/incidents").json() if i["service"] == service]
    if found:
        return found[0]
    body = {"service": service, "repo": f"acme/{service}", "alert": "ZeroDivisionError in checkout"}
    return client.post("/api/incidents", json=body).json()


def _investigate(client, service):
    id_ = _incident(client, service)["id"]
    assert client.get(f"/api/incidents/{id_}/analyze/stream").status_code == 200
    incident = client.get(f"/api/incidents/{id_}").json()
    return {**incident, "evidence": client.get(f"/api/incidents/{id_}/evidence").json()}


@pytest.mark.parametrize(("service", "commit", "runbook"), [
    ("payments-webhooks", "f2a3b4c", "payment-webhook-failures.md"),
    ("shipping-quotes", "unknown", "downstream-dependency-outage.md"),
    ("storefront-api", "unknown", "traffic-surge-capacity.md"),
    ("broken-checkout", "9f8e7d6", "bad-deploy-rollback.md"),
])
def test_replay_engine_diagnoses_without_a_model(client, service, commit, runbook):
    incident = _investigate(client, service)
    assert incident["status"] == "diagnosed"
    diagnosis, evidence = incident["diagnosis"], incident["evidence"]
    assert (diagnosis["likely_commit"], diagnosis["runbook_used"]) == (commit, runbook)
    assert evidence["engine"] == "replay" and evidence["usage"] is None
    assert evidence["validation_rejections"] == []
    assert "not in production" in diagnosis["reasoning"]


def test_without_a_replica_it_admits_it_is_guessing(client):
    body = {"service": "ghost-service", "repo": "acme/ghost-service", "alert": "errors up"}
    id_ = client.post("/api/incidents", json=body).json()["id"]
    client.get(f"/api/incidents/{id_}/analyze/stream")
    diagnosis = client.get(f"/api/incidents/{id_}").json()["diagnosis"]
    assert (diagnosis["likely_commit"], diagnosis["confidence"]) == ("unknown", "low")
    assert "could not be tested" in diagnosis["reasoning"]


def test_postmortem_without_a_model(client):
    incident = _investigate(client, "payments-webhooks")
    client.get(f"/api/incidents/{incident['id']}/resolve/stream")
    markdown = client.get(f"/api/incidents/{incident['id']}/postmortem").text
    for heading in ("Summary", "Timeline", "Root Cause", "Impact", "Resolution", "Follow-up Action Items"):
        assert f"## {heading}" in markdown
    assert "f2a3b4c" in markdown


@pytest.mark.parametrize(("key", "passcode", "budget", "engine"), [
    ("", "", 5, "replay"),
    ("k", "", 5, "claude"),
    ("k", "secret", 5, "replay"),  # visitor hasn't entered the passcode
    ("k", "", 0, "replay"),  # today's budget is spent
])
def test_engine_choice(client, monkeypatch, key, passcode, budget, engine):
    monkeypatch.setattr(settings, "anthropic_api_key", key)
    monkeypatch.setattr(settings, "demo_passcode", passcode)
    monkeypatch.setattr(streams, "_analyze_worker", lambda id_, run: None)
    monkeypatch.setattr(ratelimit.daily_runs, "consume", lambda limit: budget > 0)
    seen = []
    monkeypatch.setattr(streams, "_analyze_worker", lambda id_, run: seen.append(run.engine))
    id_ = _incident(client, "payments-webhooks")["id"]
    assert client.get(f"/api/incidents/{id_}/analyze/stream").status_code == 200
    assert seen == [engine]


def test_custom_incidents_need_the_passcode_and_templates_do_not(client, monkeypatch):
    monkeypatch.setattr(settings, "demo_passcode", "secret")
    key = client.get("/api/templates").json()[0]["external_id"]
    assert client.post("/api/incidents", json={"template": key}).status_code == 201
    body = {"service": "s", "repo": "acme/s", "alert": "x"}
    assert client.post("/api/incidents", json=body).status_code == 401
