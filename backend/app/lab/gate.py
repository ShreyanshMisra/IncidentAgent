"""Would this change bring back an outage we already solved?

Each solved incident leaves a guard: the traffic and the conditions that broke
the service. A proposed change is applied to the current code and has to live
through them. Nothing here reads the diff looking for bad patterns; it runs it.
"""
from __future__ import annotations

import json
from functools import lru_cache

from . import experiment, patching, sandbox

CHANGES_FILE = experiment.REPLICAS_DIR / "changes.json"


@lru_cache(maxsize=8)
def _main_items(service: str) -> tuple[tuple[tuple[str, str], ...], str]:
    result = experiment.get(service)
    good = [f for f in result["fixes"] if f["holds"] and f["stress_holds"]]
    if not good:
        raise ValueError(f"No tested fix holds for {service}, so there is nothing to guard yet")
    fix = next((f for f in good if f["id"] != "revert"), good[0])
    tree = patching.apply(experiment.head_tree(service), fix["diff"])
    return tuple(sorted(tree.items())), fix["title"]


def main_tree(service: str) -> patching.Tree:
    """The service as it stands after its incident was fixed."""
    return dict(_main_items(service)[0])


def main_fix(service: str) -> str:
    return _main_items(service)[1]


@lru_cache(maxsize=1)
def sample_changes() -> tuple[dict, ...]:
    """Proposed changes to try, as diffs against the current code."""
    out = []
    for c in json.loads(CHANGES_FILE.read_text()):
        main = main_tree(c["service"])
        out.append({
            "id": c["id"], "service": c["service"], "repo": experiment.scenarios()[c["service"]]["repo"],
            "title": c["title"], "author": c["author"], "description": c["description"],
            "diff": patching.diff_trees(main, patching.edit(main, c["edits"])),
        })
    return tuple(out)


def describe(service: str) -> dict:
    """What a service's guard checks, in words."""
    spec = experiment.scenarios()[service]
    return {
        "service": service, "repo": spec["repo"], "title": spec["guard"]["title"],
        "max_error_pct": spec["guard"]["max_error_pct"],
        "conditions": [c["detail"] for c in spec["conditions"]] or [spec["assumptions"][0]],
        "worse": spec["stress"]["label"], "fixed_by": main_fix(service),
    }


def check(service: str, diff: str, trusted: bool = False) -> dict:
    """Replay a service's incident with `diff` applied. Raises PatchError on a bad diff."""
    guard = describe(service)
    main = main_tree(service)
    changed = patching.apply(main, diff)
    if not trusted:
        sandbox.screen_tree(main, changed)
    runs = experiment.replay_tree(service, changed)
    limit = guard["max_error_pct"]

    def row(id_: str, title: str, blocks: bool) -> dict:
        r = runs[id_]
        ok = r["error_pct"] is not None and r["error_pct"] <= limit
        return {"id": id_, "title": title, "ok": ok, "blocks": blocks, **r}

    checks = [
        row("normal", "A normal day", True),
        row("incident", "The conditions that broke it", True),
        row("worse", guard["worse"], False),
    ]
    blocked = [c for c in checks if c["blocks"] and not c["ok"]]
    return {
        "guard": guard, "limit_pct": limit, "checks": checks,
        "verdict": "blocked" if blocked else "passed",
        "margin": checks[2]["ok"],
        "files": sorted(p for p in main.keys() | changed.keys() if main.get(p) != changed.get(p)),
        "start": experiment.scenarios()[service]["window"]["start"],
        "onset": experiment.get(service)["onset"],
    }
