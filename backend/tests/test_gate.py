"""Solved incidents block the changes that would bring them back."""
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.lab import gate, patching, sandbox
from app.main import app

EXPECTED = {
    "gateway-timeout-env": "blocked", "three-d-secure": "blocked", "cart-size": "passed",
    "drop-old-secret": "blocked", "personal-hero": "blocked", "narrow-except": "blocked",
    "bulk-discount": "blocked", "patient-pricing": "blocked",
}


@pytest.fixture
def client():
    with TestClient(app) as c:
        c.post("/api/demo/reset")
        yield c


@pytest.mark.parametrize("change", gate.sample_changes(), ids=lambda c: c["id"])
def test_sample_changes(change):
    result = gate.check(change["service"], change["diff"])  # also passes the screen
    assert result["verdict"] == EXPECTED[change["id"]]
    assert result["checks"][0]["ok"], "every sample looks fine on a normal day"


def test_solving_an_incident_creates_its_guard(client):
    assert [g["service"] for g in client.get("/api/guards").json()] == ["checkout-service"]
    assert client.post("/api/gate", json={"change": "drop-old-secret"}).status_code == 409
    id_ = next(i["id"] for i in client.get("/api/incidents").json() if i["service"] == "payments-webhooks")
    client.get(f"/api/incidents/{id_}/analyze/stream")
    assert client.post("/api/gate", json={"change": "drop-old-secret"}).json()["verdict"] == "blocked"
    guard = next(g for g in client.get("/api/guards").json() if g["service"] == "payments-webhooks")
    assert (guard["checked"], guard["blocked"], guard["incident_id"]) == (1, 1, id_)


def test_custom_diffs_are_off_in_production(client, monkeypatch):
    diff = gate.sample_changes()[0]["diff"]
    body = {"service": "checkout-service", "diff": diff}
    assert client.post("/api/gate", json=body).json()["verdict"] == "blocked"
    assert client.post("/api/gate", json={**body, "diff": "nonsense"}).status_code == 422
    monkeypatch.setattr(settings, "lab_allow_custom_code", False)
    assert client.post("/api/gate", json=body).status_code == 403


@pytest.mark.parametrize("line", [
    "x = ().__class__", "x = getattr(1, 'real')", "x = '{0.__class__}'.format(1)",
    "x = (i for i in []).gi_frame", "x = __builtins__", "def broken(:",
])
def test_code_that_reaches_for_the_interpreter_is_refused(line):
    main = gate.main_tree("checkout-service")
    path = "src/payments/config.py"
    with pytest.raises(patching.PatchError):
        sandbox.screen_tree(main, {**main, path: main[path] + line + "\n"})
