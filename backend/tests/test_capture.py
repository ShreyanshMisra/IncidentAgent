"""Building a replica from a repository and its traces."""
import json
import subprocess

import pytest

from app.lab import capture, experiment
from app.tools import DEMO_DATA_DIR

RECORDED, SERVICE = DEMO_DATA_DIR / "recorded", "ticket-sales"


@pytest.fixture(scope="module")
def repo(tmp_path_factory):
    path = tmp_path_factory.mktemp("capture") / "repo"
    subprocess.run(["git", "clone", "-q", str(RECORDED / "ticket-sales.bundle"), str(path)], check=True)
    return path


@pytest.fixture(scope="module")
def built(repo):
    traces = RECORDED / "traces.jsonl.gz"
    return capture.build(repo, "last-week", "HEAD", traces, SERVICE, "acme/ticket-sales", {})


def test_the_bundled_replica_comes_from_the_recording(built):
    stored = json.loads((experiment.CAPTURED_DIR / SERVICE / "capture.json").read_text())
    assert json.loads(json.dumps(built["bundle"])) == stored


def test_it_finds_the_slow_dependency_without_being_told(built):
    conditions = built["bundle"]["scenario"]["conditions"]
    assert [c["id"] for c in conditions] == ["slow:GET /prices/{id}"]


@pytest.mark.parametrize(("code", "complaint"), [
    ("import boto3\nfrom fastapi import FastAPI\napp = FastAPI()\n", "imports boto3"),
    ("from fastapi import FastAPI\napp = FastAPI()\nasync def f(): ...\n", "async def f"),
    ("x = 1\n", "expected one"),
])
def test_code_it_cannot_replay_is_refused(code, complaint):
    with pytest.raises(capture.CaptureError, match=complaint):
        capture.check_code({"main.py": code})


def test_a_steady_dependency_is_not_blamed():
    calls = [{"start": t / 10, "end": t / 10 + 0.05, "status": 200, "failed": False, "timed_out": False}
             for t in range(600)]
    assert capture._changed(calls, 0, 60) is None


def test_the_wrong_service_name_lists_the_right_ones(repo):
    with pytest.raises(capture.CaptureError, match=SERVICE):
        capture.build(repo, "last-week", "HEAD", RECORDED / "traces.jsonl.gz", "nope", "x/y", {})
