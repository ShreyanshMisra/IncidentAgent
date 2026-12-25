"""Opt-in agent evaluation suite. Calls the real Claude API, so it costs money.

    cd backend
    ANTHROPIC_API_KEY=sk-ant-... uv run python -m evals.run_evals [--runs 3] [--scenario ID] [--max-cost 1]

Each scenario creates an incident in a throwaway SQLite DB, runs the real
agent loop (analyze_incident) against the fixtures, and scores:

* commit accuracy        likely_commit is one of the expected values
* false-positive blame   on non-deploy incidents, a commit was named anyway
* runbook recall         runbook_used is one of the expected runbooks
* citation faithfulness  the first submission passed grounding validation
                         (no rejection, auto-correction, or fallback)
* calibration            confidence stays at or below max_confidence

plus cost (from token usage), latency, and prompt-cache hit rate. Results go
to stdout as a Markdown table and to evals/results/latest.{json,md}.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

# Point the app at a throwaway DB before anything imports app.config.
_DB = Path(tempfile.mkdtemp()) / "evals.db"
os.environ["DATABASE_URL"] = f"sqlite:///{_DB}"

from app import agent, tools  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.models import Incident  # noqa: E402
from app.timeutil import parse_ts  # noqa: E402

HERE = Path(__file__).resolve().parent
CONFIDENCE_RANK = {"low": 1, "medium": 2, "high": 3}

# USD per million tokens: (input, output, cache read, cache write).
PRICING = {
    "claude-sonnet-4-6": (3.00, 15.00, 0.30, 3.75),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-haiku-4-5": (1.00, 5.00, 0.10, 1.25),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}


def load_scenarios() -> list[dict]:
    return json.loads((HERE / "scenarios.json").read_text())


def _incident_fields(scenario: dict) -> dict:
    if "template" in scenario:
        templates = tools._load("incidents.json")
        spec = next(t for t in templates if t["external_id"] == scenario["template"])
    else:
        spec = scenario["incident"]
    detected = (
        datetime.now(UTC)
        if spec["detected_at"] == "now"
        else parse_ts(spec["detected_at"])
    )
    return {
        "service": spec["service"],
        "repo": spec["repo"],
        "alert": spec["alert"],
        "severity": spec["severity"],
        "detected_at": detected.replace(tzinfo=None),
        "signals_json": json.dumps(spec["signals"]),
    }


def cost_usd(model: str, usage: dict) -> float | None:
    price = PRICING.get(model)
    if price is None:
        return None
    p_in, p_out, p_read, p_write = price
    return (
        usage["input_tokens"] * p_in
        + usage["output_tokens"] * p_out
        + usage["cache_read_input_tokens"] * p_read
        + usage["cache_creation_input_tokens"] * p_write
    ) / 1_000_000


def run_scenario(scenario: dict, run_index: int) -> dict:
    with SessionLocal() as db:
        incident = Incident(
            external_id=f"EVAL-{scenario['id']}-{run_index}-{datetime.now().timestamp()}",
            **_incident_fields(scenario),
        )
        db.add(incident)
        db.commit()
        incident_id = incident.id
        diagnosis = agent.analyze_incident(incident_id, db)
        evidence = db.get(Incident, incident_id).evidence

    commit = diagnosis["likely_commit"]
    rejections = evidence["validation_rejections"]
    faithful = not rejections and not evidence["fallback"]
    max_conf = scenario.get("max_confidence")
    return {
        "scenario": scenario["id"],
        "kind": scenario["kind"],
        "run": run_index,
        "likely_commit": commit,
        "confidence": diagnosis["confidence"],
        "runbook_used": diagnosis["runbook_used"],
        "commit_correct": commit in scenario["expected_commits"],
        "false_positive_blame": scenario["kind"] == "non-deploy" and commit != "unknown",
        "runbook_hit": (
            diagnosis["runbook_used"] in scenario["expected_runbooks"]
            if scenario["expected_runbooks"]
            else None
        ),
        "faithful_first_submission": faithful,
        "calibrated": (
            CONFIDENCE_RANK[diagnosis["confidence"]] <= CONFIDENCE_RANK[max_conf]
            if max_conf
            else None
        ),
        "rejections": len(rejections),
        "fallback": evidence["fallback"],
        "iterations": evidence["iterations"],
        "duration_ms": evidence["duration_ms"],
        "usage": evidence["usage"],
        "cost_usd": cost_usd(evidence["model"], evidence["usage"]),
    }


def _rate(values: list[bool | None]) -> str:
    values = [v for v in values if v is not None]
    if not values:
        return "n/a"
    return f"{sum(values)}/{len(values)} ({100 * sum(values) / len(values):.0f}%)"


def within_budget(spent: list[float], max_cost: float) -> bool:
    """Whether one more run fits, if it costs as much as the dearest so far."""
    return sum(spent) + max(spent, default=0.0) <= max_cost


def summarize(results: list[dict], model: str) -> str:
    lines = [
        f"### Eval results — `{model}`, {len(results)} run(s), {datetime.now(UTC):%Y-%m-%d}",
        "",
        "| Scenario | Kind | Commit | Confidence | Runbook | Correct | Faithful | Time | Cost |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        cost = f"${r['cost_usd']:.3f}" if r["cost_usd"] is not None else "n/a"
        lines.append(
            f"| {r['scenario']} | {r['kind']} | `{r['likely_commit']}` | {r['confidence']} "
            f"| `{r['runbook_used']}` | {'✅' if r['commit_correct'] else '❌'} "
            f"| {'✅' if r['faithful_first_submission'] else '⚠️'} "
            f"| {r['duration_ms'] / 1000:.1f}s | {cost} |"
        )
    non_deploy = [r for r in results if r["kind"] == "non-deploy"]
    usage_tot = {k: sum(r["usage"][k] for r in results) for k in results[0]["usage"]}
    prompt_tokens = (
        usage_tot["input_tokens"]
        + usage_tot["cache_read_input_tokens"]
        + usage_tot["cache_creation_input_tokens"]
    )
    costs = [r["cost_usd"] for r in results if r["cost_usd"] is not None]
    lines += [
        "",
        "| Metric | Result |",
        "|---|---|",
        f"| Commit accuracy | {_rate([r['commit_correct'] for r in results])} |",
        f"| False-positive blame (non-deploy) | {_rate([r['false_positive_blame'] for r in non_deploy])} |",
        f"| Runbook recall | {_rate([r['runbook_hit'] for r in results])} |",
        f"| Citation faithfulness (first submission grounded) | "
        f"{_rate([r['faithful_first_submission'] for r in results])} |",
        f"| Confidence calibrated (incomplete evidence) | {_rate([r['calibrated'] for r in results])} |",
        f"| Median latency | {statistics.median(r['duration_ms'] for r in results) / 1000:.1f}s |",
        f"| Mean cost / investigation | {f'${statistics.mean(costs):.3f}' if costs else 'n/a'} |",
        f"| Prompt-cache hit rate | "
        f"{100 * usage_tot['cache_read_input_tokens'] / prompt_tokens:.0f}% of prompt tokens |",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runs", type=int, default=1, help="runs per scenario")
    parser.add_argument("--scenario", action="append", help="only run these scenario ids")
    parser.add_argument("--max-cost", type=float, default=1.0, help="stop before spending more (USD)")
    args = parser.parse_args()

    if not settings.anthropic_api_key:
        print("ANTHROPIC_API_KEY is not set; the eval suite calls the real API.", file=sys.stderr)
        return 2

    if settings.anthropic_model not in PRICING:
        print(f"No price known for {settings.anthropic_model}, so --max-cost can't work. "
              "Add it to PRICING.", file=sys.stderr)
        return 2

    scenarios = load_scenarios()
    if args.scenario:
        scenarios = [s for s in scenarios if s["id"] in args.scenario]
    init_db()

    results: list[dict] = []
    # Every scenario once before any repeats, so a small budget still covers them all.
    for i, scenario in [(i, s) for i in range(args.runs) for s in scenarios]:
        spent = [r["cost_usd"] or 0.0 for r in results]
        if not within_budget(spent, args.max_cost):
            print(f"Stopped at ${sum(spent):.2f}: another run could pass --max-cost.", file=sys.stderr)
            break
        print(f"→ {scenario['id']} (run {i + 1}/{args.runs})", file=sys.stderr)
        results.append(run_scenario(scenario, i))

    report = summarize(results, settings.anthropic_model)
    print(report)
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / "latest.json").write_text(json.dumps(results, indent=2))
    (out / "latest.md").write_text(report + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
