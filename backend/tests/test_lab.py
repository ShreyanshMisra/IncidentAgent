"""The replay lab: patches really apply, replays are repeatable, verdicts hold."""
import json

import pytest
from fastapi.testclient import TestClient

from app.lab import experiment, patching
from app.lab.attribution import minimal_failing_sets, necessary, shapley
from app.lab.runner import LabError, run_worlds
from app.main import app
from app.tools import DEMO_DATA_DIR

SERVICES = sorted(experiment.scenarios())


@pytest.mark.parametrize("service", SERVICES)
def test_every_commit_applies_and_reverts(service):
    tree = experiment.base_tree(service)
    for commit in experiment.commits_for(service):
        after = patching.apply(tree, commit["patch"])
        assert patching.apply_reverse(after, commit["patch"]) == tree
        tree = after


def test_broken_checkout_replica_is_the_runnable_app():
    head = experiment.head_tree("broken-checkout")["app.py"]
    assert head == (DEMO_DATA_DIR / "broken-app" / "app.py").read_text()


@pytest.mark.parametrize("diff", ["hello", "--- a/../x\n+++ b/../x\n@@ -1 +1 @@\n-a\n+b\n",
                                  "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-nope\n+b\n"])
def test_bad_diffs_are_refused(diff):
    with pytest.raises(patching.PatchError):
        patching.apply({"x": "a\n"}, diff)


def test_verdict_follows_necessity_not_the_larger_share():
    # The trigger does slightly more alone, so Shapley ranks it above the commit.
    errors = {frozenset(): 0.4, frozenset({"commit"}): 0.4, frozenset({"slow"}): 1.7,
              frozenset({"commit", "slow"}): 12.4}
    value, factors = errors.__getitem__, ["commit", "slow"]
    shares = shapley(factors, value)
    assert shares["slow"] > shares["commit"]
    assert sum(shares.values()) == pytest.approx(12.0)
    assert necessary(factors, value, 5) == factors
    assert minimal_failing_sets(factors, value, 5) == [frozenset(factors)]


@pytest.mark.parametrize(("service", "commit", "latent", "conditions"), [
    ("checkout-service", "a1b2c3d", [], ["gateway_stalls"]),
    ("payments-webhooks", "f2a3b4c", [], []),
    ("shipping-quotes", None, [], ["carrier_outage"]),
    ("storefront-api", None, [], ["traffic_surge"]),
    ("broken-checkout", "9f8e7d6", ["7c6b5a4"], []),
    ("ticket-sales", "9081983", ["1c61762"], ["slow:GET /prices/{id}"]),
])
def test_bundled_results_are_current(service, commit, latent, conditions):
    """Fails when code or fixtures changed without `python -m app.lab.experiment`."""
    result = json.loads(experiment._shipped(service).read_text())
    plan = experiment._Plan(service)
    worlds, _ = experiment._plan_worlds(plan)
    assert result["receipt"]["inputs"] == experiment.inputs_hash(plan.job(worlds))
    assert result["status"] == "reproduced"
    cause = result["cause"]
    assert (cause["commit"], cause["latent"], cause["conditions"]) == (commit, latent, conditions)


@pytest.mark.parametrize("service", SERVICES)
def test_rerun_reproduces_the_receipt(service):
    """Also guards against Python versions or platforms that do the arithmetic differently."""
    shipped = json.loads(experiment._shipped(service).read_text())
    assert experiment.run(service)["receipt"] == shipped["receipt"]


def _run_source(source: str) -> dict:
    job = {"service": "storefront-api", "params": {"requests_per_minute": 60, "background_error_rate": 0},
           "conditions": [], "epoch": 0, "scale": 1, "step_seconds": 10, "duration_seconds": 10, "seed": 1,
           "trees": {"t": {"src/__init__.py": "", "src/app.py": source}},
           "worlds": [{"id": "w", "versions": [{"at": 0, "tree": "t"}], "conditions": []}]}
    return run_worlds(job, timeout=20)["w"]


@pytest.mark.parametrize("source", ["import socket\n", "import subprocess\n", "open('/etc/passwd')\n",
                                    "import json\njson.codecs.open('/etc/passwd')\n"])
def test_replica_code_cannot_reach_the_host(source):
    assert "build_error" in _run_source(source)


def test_a_hung_replica_is_an_error_not_a_verdict():
    job = {"service": "storefront-api", "params": {}, "conditions": [], "epoch": 0, "scale": 1,
           "step_seconds": 10, "duration_seconds": 10, "seed": 1,
           "trees": {"t": {"src/__init__.py": "", "src/app.py": "while True: pass\n"}},
           "worlds": [{"id": "w", "versions": [{"at": 0, "tree": "t"}], "conditions": []}]}
    with pytest.raises(LabError):
        run_worlds(job, timeout=2)


def test_experiment_endpoint():
    with TestClient(app) as client:
        incidents = {i["service"]: i["id"] for i in client.get("/api/incidents").json()}
        body = client.get(f"/api/incidents/{incidents['checkout-service']}/experiment").json()
        assert body["cause"]["commit"] == "a1b2c3d"
        assert client.get("/api/incidents/999999/experiment").status_code == 404
