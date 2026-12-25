"""The feature file is rebuilt every five minutes by a query on one node of a database cluster."""
import json
import random
import sqlite3
import sys
from importlib.resources import files

from code_under_test import bot_management

MINUTE = 60
NODES, FEATURES = 20, 60
START, GRANT, END = -15 * MINUTE, 0, 205 * MINUTE  # 10:50 to 14:30 UTC; the grant lands at 11:05
ROLLOUT_FROM, ROLLOUT_TO = 15 * MINUTE, 115 * MINUTE  # nodes updated from 11:20 to 13:00


def node(grants: bool, copies: int) -> sqlite3.Connection:
    """A database whose system tables show only what the user has been granted."""
    db = sqlite3.connect(":memory:")
    db.execute("ATTACH ':memory:' AS system")
    db.execute('CREATE TABLE system.columns (database TEXT, "table" TEXT, name TEXT, type TEXT)')
    visible = ["default"] + (["r0"] * copies if grants else [])
    db.executemany("INSERT INTO system.columns VALUES (?, 'http_requests_features', ?, 'Float64')",
                   [(d, f"feature_{i:02}") for d in visible for i in range(FEATURES)])
    return db


def play(on, params):
    luck = random.Random(params["seed"])
    query = files("code_under_test").joinpath("features.sql").read_text()
    updates = [luck.uniform(ROLLOUT_FROM, ROLLOUT_TO) for _ in range(NODES)]
    old, new = node(False, params["copies"]), node(True, params["copies"])
    model, sizes, series, error = None, [], [], None
    for t in range(START, END, 5 * MINUTE):
        n = luck.randrange(NODES)
        granted = "grant" in on and t >= updates[n]
        rows = (new if granted else old).execute(query).fetchall()
        sizes.append(len(rows))
        try:
            model = bot_management.load([name for name, _ in rows], model)
            failed = 0.0
        except Exception as exc:  # the proxy worker panics, so every request it handles is a 5xx
            failed, error = 100.0, error or f"{type(exc).__name__}: {exc}"
        series.append([t, failed])
    after = [v for t, v in series if t >= ROLLOUT_FROM]
    flips = sum(a[1] != b[1] for a, b in zip(series, series[1:], strict=False))
    first = next((t for t, v in series if v), None)
    return {
        "failed_pct": round(sum(after) / len(after), 1), "series": series,
        "facts": {
            "grew": [max(sizes) > 2 * min(sizes), f"The file grows from {min(sizes)} rows to {max(sizes)}"],
            "panic": [error is not None, f"Loading it fails with {error}" if error else "It loads"],
            "flicker": [flips >= 4, f"It fails and recovers {flips // 2} times before it stays down"],
            "stays": [all(v for t, v in series if t >= ROLLOUT_TO), "Once every node is updated, it never recovers"],
            "start": [first is not None and first >= ROLLOUT_FROM,
                      f"First failure {first // 60} min after the change" if first is not None else "It never fails"],
        },
    }


job = json.load(sys.stdin)
print(json.dumps(play(job["on"], job["params"])))
