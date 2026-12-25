"""Starts the simulator in a child process and collects what it reports."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

RUNTIME = Path(__file__).resolve().parent / "runtime"

# One batch at a time: a replay is CPU-bound and the demo host is small.
_slot = threading.Lock()


class LabError(RuntimeError):
    """The simulator could not finish. No verdict may be drawn."""


@lru_cache(maxsize=1)
def engine_hash() -> str:
    """Identifies the simulator's own code, so a receipt pins what ran."""
    h = hashlib.sha256()
    for path in sorted(RUNTIME.glob("*.py")):
        h.update(path.name.encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def run_worlds(
    job: dict, on_result: Callable[[dict], None] | None = None, timeout: float = 240.0
) -> dict[str, dict]:
    """Run every world in the job. Returns {world id: result}.

    The child gets no environment and no arguments: secrets in this process are
    out of its reach even if replica code misbehaves.
    """
    results: dict[str, dict] = {}
    with _slot:
        child = subprocess.Popen(
            [sys.executable, "-I", str(RUNTIME / "worker.py")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env={}, cwd=str(RUNTIME),
        )
        killer = threading.Timer(timeout, child.kill)
        killer.start()
        try:
            try:
                child.stdin.write(json.dumps({**job, "cpu_seconds": int(timeout)}))
                child.stdin.close()
            except BrokenPipeError:
                pass  # the child died early; its exit code is reported below
            for line in child.stdout:
                result = json.loads(line)
                results[result.pop("id")] = result
                if on_result:
                    on_result(result)
            stderr = child.stderr.read()
            code = child.wait()
        finally:
            killer.cancel()
            if child.poll() is None:
                child.kill()
            child.stdout.close()
            child.stderr.close()
    missing = [w["id"] for w in job["worlds"] if w["id"] not in results]
    if code != 0 or missing:
        tail = stderr.strip().splitlines()[-1:] or [f"exit code {code}"]
        raise LabError(f"The replay stopped after {len(results)} of {len(job['worlds'])}: {tail[0]}")
    return results
