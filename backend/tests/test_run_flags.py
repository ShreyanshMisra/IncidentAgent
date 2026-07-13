"""Tests for the live-run flags surfaced on the incident endpoints.

A run in flight lives only in the in-memory SSE registry (app.streams), not in
the DB — incident.status stays 'open' until the agent finishes. These flags let
the UI reattach to a live stream after navigating away, so we verify they flip
with the registry and reach the API responses.
"""
import pytest
from fastapi.testclient import TestClient

from app import streams
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def incident_id(client):
    # A custom incident is enough; we never actually run the agent here.
    resp = client.post(
        "/api/incidents",
        json={
            "service": "checkout-service",
            "repo": "acme/checkout-service",
            "alert": "test alert",
        },
    )
    assert resp.status_code == 201
    return resp.json()["id"]


def test_flags_default_false(client, incident_id):
    data = client.get(f"/api/incidents/{incident_id}").json()
    assert data["analysis_running"] is False
    assert data["postmortem_running"] is False


def test_probes_never_start_a_run(incident_id):
    # The read-only probes must not populate the registry (unlike get_or_start).
    assert streams.is_analysis_running(incident_id) is False
    assert streams.is_postmortem_running(incident_id) is False
    assert incident_id not in streams._analysis_registry
    assert incident_id not in streams._postmortem_registry


def test_analysis_flag_reflects_registry(client, incident_id):
    run = streams.StreamRun()
    streams._analysis_registry[incident_id] = run
    try:
        assert streams.is_analysis_running(incident_id) is True
        data = client.get(f"/api/incidents/{incident_id}").json()
        assert data["analysis_running"] is True
        assert data["postmortem_running"] is False

        # It also shows up in the list endpoint.
        row = next(
            r
            for r in client.get("/api/incidents").json()
            if r["id"] == incident_id
        )
        assert row["analysis_running"] is True

        # A finished run no longer counts as in flight.
        run.finish()
        assert streams.is_analysis_running(incident_id) is False
        data = client.get(f"/api/incidents/{incident_id}").json()
        assert data["analysis_running"] is False
    finally:
        streams._analysis_registry.pop(incident_id, None)


def test_postmortem_flag_reflects_registry(client, incident_id):
    run = streams.StreamRun()
    streams._postmortem_registry[incident_id] = run
    try:
        assert streams.is_postmortem_running(incident_id) is True
        data = client.get(f"/api/incidents/{incident_id}").json()
        assert data["postmortem_running"] is True
        assert data["analysis_running"] is False
    finally:
        streams._postmortem_registry.pop(incident_id, None)
