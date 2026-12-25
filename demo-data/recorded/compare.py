"""Put what the replay said next to what the real service did.

    python compare.py    # after record.py or app.lab.capture

Reads measured.json (record.py), predicted.json (replays saved before those
runs) and the bundled replay, and writes validation.json for the app to show.
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAPTURED = HERE.parent / "captured" / "ticket-sales"


def main() -> None:
    measured = {r["id"]: r for r in json.loads((HERE / "measured.json").read_text())["runs"]}
    predicted = json.loads((HERE / "predicted.json").read_text())["predictions"]
    worlds = json.loads((CAPTURED / "result.json").read_text())["worlds"]
    everything = max(worlds, key=lambda w: len(w["on"]))

    def without(factor: str) -> float:
        rest = set(everything["on"]) - {factor}
        return next(w["error_pct"] for w in worlds if set(w["on"]) == rest)

    def row(label: str, replay: list[float], *runs: str, unseen: bool = False) -> dict:
        return {"label": label, "predicted": [min(replay), max(replay)],
                "measured": [measured[r]["error_pct"] for r in runs], "unseen": unseen}

    rows = [row("Everything, as it happened", [everything["error_pct"]], "incident", "incident-again")]
    for run in ("without-longer-timeout", "without-retries"):
        commit = measured[run]["left_out"][0]
        rows.append(row(f"Without {commit}", [without(commit)], run))
    slow = next(f for f in everything["on"] if f.startswith("slow:"))
    rows.append(row("Without the slow pricing service", [without(slow)], "without-slow-pricing"))
    for run in sorted((r for r in measured if "-hang-" in r), key=lambda r: measured[r]["hang_share"]):
        share = measured[run]["hang_share"]
        rows.append(row(f"{share:.0%} of pricing calls hang", predicted[f"{share:g}"], run, unseen=True))
    unseen = [r for r in rows if r["unseen"]]
    misses = [max(r["predicted"][0] - r["measured"][0], r["measured"][0] - r["predicted"][1], 0) for r in unseen]
    (CAPTURED / "validation.json").write_text(json.dumps({
        "about": "The same service was then run for real, with real FastAPI, httpx and SQLAlchemy, "
                 "leaving out one part or changing how often pricing hangs.",
        "unseen_note": f"These predictions were saved before the runs they predict. {misses.count(0)} of {len(misses)} "
                       f"fell inside the predicted range. The furthest was {max(misses):.1f} points outside.",
        "rows": rows,
    }, indent=1) + "\n")
    for r in rows:
        print(f"{r['label']:36}{r['predicted'][0]:>7.1f} to {r['predicted'][1]:.1f}%   real {r['measured']}")


if __name__ == "__main__":
    main()
