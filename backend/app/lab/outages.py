"""Well-known outages, rebuilt from their public reports and taken apart.

    uv run python -m app.lab.outages                    rebuild every bundled result
    uv run python -m app.lab.outages chatgpt-2023       just one

Each folder in demo-data/outages has a small system (code/), a driver that
exercises it (drive.py), and case.json: what the report says, what went wrong as
separate switches, and the fixes. Every combination of switches runs for real.

These are our models, written knowing the answer. A result shows that the
published explanation is enough to cause the failure and which parts of it are
needed. It doesn't show that we would have found the cause without the report.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

from ..tools import DEMO_DATA_DIR
from . import patching
from .attribution import all_worlds, largest_effect, minimal_failing_sets, necessary
from .runner import RUNTIME, engine_hash

OUTAGES_DIR = DEMO_DATA_DIR / "outages"
FAILS_AT_PCT = 1.0
TIMEOUT_S = 180


class OutageError(RuntimeError):
    """A model didn't run. No result may be drawn."""


def case_ids() -> list[str]:
    return sorted(p.parent.name for p in OUTAGES_DIR.glob("*/case.json"))


@lru_cache(maxsize=32)
def load_case(id_: str) -> dict:
    return json.loads((OUTAGES_DIR / id_ / "case.json").read_text())


def base_tree(id_: str) -> patching.Tree:
    root = OUTAGES_DIR / id_ / "code"
    return {
        str(p.relative_to(root)): p.read_text()
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def edit(tree: patching.Tree, edits: list[dict]) -> patching.Tree:
    """Like patching.edit, and an edit with no old text adds a file."""
    for e in edits:
        tree = patching.edit(tree, [e]) if e["old"] else {**tree, e["path"]: e["new"]}
    return tree


def tree_with(case: dict, on: frozenset[str], fix: dict | None = None) -> patching.Tree:
    """The system with the chosen factors in place, and maybe a fix on top."""
    tree = base_tree(case["id"])
    for f in case["factors"]:
        if f["id"] in on:
            tree = edit(tree, f.get("edits", []))
    return edit(tree, fix["edits"]) if fix else tree


def play(case: dict, tree: patching.Tree, on: frozenset[str], params: dict) -> dict:
    """Run the driver once against one version of the system."""
    needs = tree.get("requirements.txt", "").split()
    python = [sys.executable]
    if needs:  # a real third-party library, at the exact version under test
        python = [
            "uv",
            "run",
            "--no-project",
            "--quiet",
            "--python",
            "3.12",
            "--with",
            "greenlet",
            *(arg for n in needs for arg in ("--with", n)),
            "python",
        ]
    with tempfile.TemporaryDirectory(prefix="outage-") as tmp:
        for path, text in tree.items():
            target = Path(tmp) / "code_under_test" / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        keep = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "UV_CACHE_DIR") if k in os.environ}
        env = {**keep, "PYTHONPATH": f"{tmp}{os.pathsep}{RUNTIME}", "PYTHONDONTWRITEBYTECODE": "1"}
        job = json.dumps({"on": sorted(on), "params": {**case.get("params", {}), **params}})
        done = subprocess.run(
            [*python, str(OUTAGES_DIR / case["id"] / "drive.py")],
            input=job,
            text=True,
            capture_output=True,
            env=env,
            cwd=tmp,
            timeout=TIMEOUT_S,
        )
    if done.returncode:
        last = done.stderr.strip().splitlines()[-1:] or ["no output"]
        raise OutageError(f"{case['id']} with {sorted(on) or 'nothing'}: {last[0]}")
    return json.loads(done.stdout)


def inputs_hash(id_: str) -> str:
    h = hashlib.sha256(engine_hash().encode() + Path(__file__).read_bytes())
    for path in sorted((OUTAGES_DIR / id_).rglob("*")):
        if path.is_file() and path.name != "result.json" and "__pycache__" not in path.parts:
            h.update(str(path.relative_to(OUTAGES_DIR)).encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def run(id_: str) -> dict:
    """Every combination, every fix, and the sweep."""
    case = load_case(id_)
    factors = [f["id"] for f in case["factors"]]
    everything = frozenset(factors)
    worlds, sweep = all_worlds(factors), case.get("sweep")
    jobs = [(tree_with(case, on), on, {}) for on in worlds]
    jobs += [(tree_with(case, everything, fix), everything, {}) for fix in case["fixes"]]
    for v in sweep["values"] if sweep else []:
        jobs.append((tree_with(case, everything), everything, {**sweep.get("params", {}), sweep["param"]: v}))
    # A model that times real CPU work needs the machine to itself.
    with ThreadPoolExecutor(1 if case.get("measures_cpu") else 4) as pool:
        results = list(pool.map(lambda job: play(case, *job), jobs))

    by_world = dict(zip(worlds, results, strict=False))
    fixed = results[len(worlds) : len(worlds) + len(case["fixes"])]
    swept = results[len(worlds) + len(case["fixes"]) :]
    values = {on: r["failed_pct"] for on, r in by_world.items()}
    value = values.__getitem__
    needed = necessary(factors, value, FAILS_AT_PCT)
    full = by_world[everything]
    base = tree_with(case, frozenset())
    return {
        "id": id_,
        "inputs": inputs_hash(id_),
        "failed_pct": full["failed_pct"],
        "reproduced": full["failed_pct"] >= FAILS_AT_PCT,
        "needed": needed,
        "minimal_sets": [sorted(s) for s in minimal_failing_sets(factors, value, FAILS_AT_PCT)],
        "factors": [
            {
                "id": f["id"],
                "short": f["short"], "label": f["label"],
                "detail": f["detail"],
                "kind": f["kind"],
                "verdict": "needed"
                if f["id"] in needed
                else "contributor"
                if largest_effect(f["id"], factors, value) >= FAILS_AT_PCT
                else "no_effect",
                "diff": patching.diff_trees(base, edit(base, f["edits"])) if f.get("edits") else None,
            }
            for f in case["factors"]
        ],
        "worlds": [
            {
                "on": [f for f in factors if f in on],
                "failed_pct": values[on],
                "series": r["series"],
                "fails": values[on] >= FAILS_AT_PCT,
            }
            for on, r in by_world.items()
        ],
        "facts": [
            {"says": f["says"], "shown": full["facts"][f["id"]][1], "ok": full["facts"][f["id"]][0]}
            for f in case["facts"]
        ],
        "fixes": [
            {
                "title": fix["title"],
                "source": fix["source"],
                "failed_pct": r["failed_pct"],
                "holds": r["failed_pct"] < FAILS_AT_PCT,
                "note": fix.get("note"),
                "diff": patching.diff_trees(tree_with(case, everything), tree_with(case, everything, fix)),
            }
            for fix, r in zip(case["fixes"], fixed, strict=True)
        ],
        "sweep": sweep
        and {
            "label": sweep["label"],
            "unit": sweep["unit"],
            "measure": sweep["measure"],
            "note": sweep["note"],
            "actual": sweep.get("actual"),
            "points": [[v, r["failed_pct"]] for v, r in zip(sweep["values"], swept, strict=True)],
        },
        "runs": len(jobs),
    }


def present(id_: str) -> dict:
    """The case and its bundled result, as the app shows it."""
    case = load_case(id_)
    result = json.loads((OUTAGES_DIR / id_ / "result.json").read_text())
    shown = (
        "company",
        "title",
        "date",
        "sources",
        "basis",
        "basis_detail",
        "summary",
        "finding",
        "measure",
        "limits",
        "start",
    )
    return {**{k: case.get(k) for k in shown}, **result}


def summaries() -> list[dict]:
    """Newest outage first."""
    rows = [present(i) for i in case_ids()]
    keep = ("id", "company", "title", "date", "basis", "finding", "failed_pct", "measure", "runs")
    return [
        {**{k: r[k] for k in keep}, "needed": len(r["needed"]), "of": len(r["factors"])}
        for r in sorted(rows, key=lambda r: r["date"], reverse=True)
    ]


def main(argv: list[str] | None = None) -> int:
    ids = (sys.argv[1:] if argv is None else argv) or case_ids()
    if unknown := [i for i in ids if i not in case_ids()]:
        print(
            f"outages: no such outage: {', '.join(unknown)}. There are: {', '.join(case_ids())}",
            file=sys.stderr,
        )
        return 2
    code = 0
    for id_ in ids:
        try:
            result = run(id_)
        except (OutageError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            print(f"{id_}: didn't run. {exc}", file=sys.stderr)
            code = 1
            continue
        (OUTAGES_DIR / id_ / "result.json").write_text(json.dumps(result, separators=(",", ":")) + "\n")
        matched = sum(f["ok"] for f in result["facts"])
        held = sum(f["holds"] for f in result["fixes"])
        print(
            f"{id_}: {result['failed_pct']:g}% fail. "
            f"{len(result['needed'])} of {len(result['factors'])} factors needed. "
            f"Matches {matched} of {len(result['facts'])} statements. "
            f"{held} of {len(result['fixes'])} fixes hold. {result['runs']} runs."
        )
    return code


if __name__ == "__main__":
    sys.exit(main())
