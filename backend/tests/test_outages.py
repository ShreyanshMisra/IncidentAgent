"""The rebuilt public outages: the bundled results are current and say what we claim."""
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from app.lab import outages
from app.main import app


def _bundled(id_: str) -> dict:
    return json.loads((outages.OUTAGES_DIR / id_ / "result.json").read_text())


@pytest.mark.parametrize("id_", outages.case_ids())
def test_bundled_result_is_current_and_matches_the_report(id_):
    result = _bundled(id_)
    assert result["inputs"] == outages.inputs_hash(id_), f"run: uv run python -m app.lab.outages {id_}"
    assert result["reproduced"]
    # OpenAI saw mostly errors. Our mix gives wrong data slightly more often, and the page says so.
    misses = [f["says"] for f in result["facts"] if not f["ok"]]
    known = {"chatgpt-2023": ["In most cases, this results in an unrecoverable server error"]}
    assert misses == known.get(id_, [])
    assert not result["worlds"][0]["fails"], "the safe version has to work"
    assert any(f["holds"] for f in result["fixes"])


def test_which_parts_were_not_needed():
    factors = [(i, f) for i in outages.case_ids() for f in _bundled(i)["factors"]]
    spare = [(i, f["id"]) for i, f in factors if f["verdict"] != "needed"]
    assert spare == [("google-cloud-2025", "no-backoff")]


# The others need a download or time real CPU work, so they aren't rerun here.
@pytest.mark.parametrize("id_", ["cloudflare-2025-11", "crowdstrike-2024"])
def test_rerunning_gives_the_same_numbers(id_):
    if id_ == "crowdstrike-2024" and not shutil.which("cc"):
        pytest.skip("needs a C compiler")
    again, stored = json.loads(json.dumps(outages.run(id_))), _bundled(id_)
    for key in ("worlds", "needed", "minimal_sets", "sweep"):
        assert again[key] == stored[key]
    assert [f["failed_pct"] for f in again["fixes"]] == [f["failed_pct"] for f in stored["fixes"]]


def test_the_api_lists_newest_first():
    with TestClient(app) as client:
        rows = client.get("/api/outages").json()
        assert [r["date"] for r in rows] == sorted((r["date"] for r in rows), reverse=True)
        assert client.get(f"/api/outages/{rows[0]['id']}").json()["sources"]
        assert client.get("/api/outages/..%2Fcaptured").status_code == 404
