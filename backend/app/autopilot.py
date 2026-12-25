"""Investigate an incident with no model at all.

It takes the steps Claude would, through the same tools and the same validator,
and writes up what the replay found. It reads only tool results: never the eval
answers or the seeded diagnosis. Where a service has no replica it can only
line up timestamps, so it says so and stays at low confidence.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from . import agent
from .models import Incident
from .timeutil import iso_z, parse_ts

MODEL_LABEL = "none (replay only)"
LOOKBACK_MINUTES = 72 * 60
# With no replica, only a change this close before onset is worth naming.
SUSPICIOUS_GAP = timedelta(minutes=30)
UNIT_SCALE = {"%": 100, "ms": 1000}


def investigate(incident: Incident, state: agent.RunState, emit) -> agent.Outcome:
    """Run every tool in order, then conclude from what came back."""
    anchor = incident.detected_at.replace(tzinfo=UTC)
    emit({"type": "start", "incident": incident.external_id, "model": MODEL_LABEL})
    steps = iter(range(1, 100))

    def call(name: str, **tool_input) -> None:
        id_ = f"step_{next(steps)}"
        emit({"type": "tool_call_started", "id": id_, "tool": name})
        emit({"type": "tool_call", "id": id_, "tool": name, "input": tool_input})
        agent.call_tool(state, emit, id_, name, tool_input, anchor)

    call("get_service_metrics", service=incident.service)
    call("get_recent_commits", repo=incident.repo, before=iso_z(incident.detected_at),
         window_minutes=LOOKBACK_MINUTES)
    if agent.experiment.has_replica(incident.service, incident.repo):
        call("replay_incident", service=incident.service)
    call("search_runbooks", query=_runbook_query(incident, state), service=incident.service)
    rates = _impact_input(incident, state)
    if rates:
        call("estimate_impact", service=incident.service, **rates)

    diagnosis, problems = agent.validate_diagnosis(conclude(incident, state), state)
    if problems:  # a bug here must not become a confident wrong answer
        state.rejections.append({"submitted": diagnosis, "problems": problems, "auto_corrected": True})
        diagnosis = agent._auto_correct(diagnosis, problems, state)
    emit({"type": "diagnosis", "id": None, "diagnosis": diagnosis})
    return agent.Outcome(diagnosis, MODEL_LABEL)


def _output(state: agent.RunState, name: str):
    return next((c["output"] for c in reversed(state.tool_calls)
                 if c["name"] == name and not c["is_error"]), None)


def _runbook_query(incident: Incident, state: agent.RunState) -> str:
    parts = [incident.alert, *incident.signals]
    replay = state.replay
    if replay and replay["cause"]["commit"] and not replay["cause"]["conditions"]:
        parts.append("bad deploy, roll back the release")
    return " ".join(parts)[:600]


def _impact_input(incident: Incident, state: agent.RunState) -> dict | None:
    metrics = _output(state, "get_service_metrics")
    if not metrics or not metrics["symptom_onset"]:
        return None
    onset = parse_ts(metrics["symptom_onset"]["timestamp"])
    minutes = (incident.detected_at.replace(tzinfo=UTC) - onset).total_seconds() / 60
    latest = metrics["points"][-1]["error_rate_pct"]
    return {
        "error_rate": round(latest / 100, 4),
        "baseline_error_rate": round(metrics["baseline"]["error_rate_pct"] / 100, 4),
        "window_minutes": max(1, round(minutes)),
    }


# --- conclusions ---------------------------------------------------------------

def conclude(incident: Incident, state: agent.RunState) -> dict:
    """A diagnosis built only from this run's tool results."""
    runbook = next((name for name, hit in state.runbooks.items() if hit["service_match"]), "none")
    replay = state.replay
    if replay and replay["status"] == "reproduced":
        commit = replay["cause"]["commit"] or "unknown"
        confidence = "high" if not state.missing_evidence() else "medium"
        reasoning, steps = _explain_replay(state), _next_steps(replay)
    else:
        commit, confidence, reasoning, steps = _by_timing(incident, state)
    return {
        "likely_commit": commit, "confidence": confidence, "reasoning": reasoning,
        "runbook_used": runbook, "impact_summary": _impact(state), "suggested_next_steps": steps,
    }


def _onset_line(state: agent.RunState) -> str:
    metrics = _output(state, "get_service_metrics")
    if not metrics:
        return "**Onset:** metrics are unavailable for this service, so the start time is unconfirmed."
    onset = metrics["symptom_onset"]
    if not onset:
        return "**Onset:** the metrics show no clear jump in errors."
    peak = max(p["error_rate_pct"] for p in metrics["points"])
    return (f"**Onset:** errors sat near {metrics['baseline']['error_rate_pct']:g}% until "
            f"{parse_ts(onset['timestamp']):%H:%M} UTC, then rose to {peak:g}%.")


def _explain_replay(state: agent.RunState) -> str:
    replay = state.replay
    cleared = [f for f in replay["factors"] if f["kind"] == "commit" and f["verdict"] == "no_effect"]
    untested = [f for f in replay["factors"] if f["verdict"] == "not_tested"]
    lines = [_onset_line(state), f"**Replay:** {replay['finding']}"]
    if cleared:
        lines.append("**Cleared:** " + " ".join(f"`{f['id']}`: {_lower(f['reason'])}" for f in cleared))
    if untested:
        lines.append("**Not tested:** " + " ".join(f"`{f['id']}`: {_lower(f['reason'])}" for f in untested))
    lines.append("**How sure:** this was reproduced in our replica, not in production. "
                 f"It {replay['repeat_runs']}.{_limits(replay)}")
    return "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1))


def _lower(sentence: str) -> str:
    return sentence[0].lower() + sentence[1:]


def _limits(replay: dict) -> str:
    edge = replay["claim_needs"]
    if not edge:
        return ""
    value = edge["at_least"] * UNIT_SCALE.get(edge["unit"], 1)
    return f" It doesn't happen below {value:g}{edge['unit']} ({_lower(edge['condition'])})."


def _next_steps(replay: dict) -> list[str]:
    fixes = replay["fixes"]
    steps = []
    solid = [f for f in fixes if f["holds"] and f["holds_when_worse"]]
    fragile = [f for f in fixes if f["holds"] and not f["holds_when_worse"]]
    failed = [f for f in fixes if not f["holds"]]
    if solid:
        steps.append(f"{solid[0]['title']}. In the replay, errors fall to {solid[0]['error_pct']:g}%.")
        others = " Or: ".join(f"{f['title']}." for f in solid[1:])
        if others:
            rolled_back = solid[0]["source"] == "rollback"
            lead = "Then ship a lasting fix" if rolled_back else "These also hold in the replay"
            steps.append(f"{lead}. {others}")
    steps += [f"Don't rely on this alone: {_lower(f['title'])}. It holds today and fails with "
              f"{_lower(f['worse_means'])}." for f in fragile]
    steps += [f"Skip this: {_lower(f['title'])}. The replay still fails with it." for f in failed]
    steps.append("Watch the error rate return to its baseline before closing the incident.")
    return steps


def _by_timing(incident: Incident, state: agent.RunState) -> tuple[str, str, str, list[str]]:
    """No replay to go on. Line up timestamps, and be plain that it's a guess."""
    onset = parse_ts(state.symptom_onset) if state.symptom_onset else None
    before = onset or incident.detected_at.replace(tzinfo=UTC)
    recent = [
        c for c in state.commits.values()
        if timedelta(0) <= before - parse_ts(c["timestamp"]) <= SUSPICIOUS_GAP
        and any(not f.endswith(".md") and not f.startswith("tests/") for f in c["files_changed"] or ["?"])
    ]
    lines = [_onset_line(state)]
    if len(recent) == 1:
        suspect = recent[0]["hash"]
        minutes = round((before - parse_ts(recent[0]["timestamp"])).total_seconds() / 60)
        lines.append(f"**Suspect:** `{suspect}` landed {minutes} minutes before the failure and is the only "
                     "code change in the half hour before it.")
        steps = [f"Read the diff of `{suspect}` and check whether it could cause these symptoms.",
                 f"If it could, roll back `{suspect}` and watch the error rate."]
    else:
        suspect = "unknown"
        found = f"{len(recent)} code changes landed" if recent else "no code change landed"
        lines.append(f"**Suspects:** {found} in the half hour before the failure, "
                     "so timing names no one commit.")
        steps = ["Compare the recent diffs with the symptoms.",
                 "Check dependencies and traffic for the same period."]
    why = ("the replay did not match the recorded incident" if state.replay
           else "there is no replica of this service")
    lines.append(f"**How sure:** this rests on timing alone. The cause could not be tested because {why}.")
    return suspect, "low", "\n".join(f"{i}. {line}" for i, line in enumerate(lines, 1)), steps


def _impact(state: agent.RunState) -> str:
    impact = _output(state, "estimate_impact")
    if not impact:
        return "Not estimated: traffic or metrics data is unavailable for this service."
    failed = f"About {impact['failed_requests']:,} failed {impact['failed_event_label']}"
    window = f"in the first {impact['window_minutes']} minutes"
    if impact.get("note"):
        return f"{failed} {window}. No direct customer orders run through this path."
    return (f"{failed} {window}, affecting about {impact['affected_users']:,} users and "
            f"${impact['estimated_dollar_impact_usd']:,.0f} of orders "
            f"({impact['math']['estimated_dollar_impact']}).")


# --- postmortem ----------------------------------------------------------------

def postmortem(incident: Incident, resolved_at: datetime) -> str:
    """A blameless postmortem assembled from the stored record."""
    diagnosis, evidence = incident.diagnosis, incident.evidence or {}
    outputs = {c["name"]: c["output"] for c in evidence.get("tool_calls", []) if not c["is_error"]}
    replay = outputs.get("replay_incident")
    commits = outputs.get("get_recent_commits")
    commits = {c["hash"]: c for c in commits} if isinstance(commits, list) else {}

    named = [diagnosis["likely_commit"]] if diagnosis["likely_commit"] in commits else []
    if replay:
        named += [h for h in replay["cause"]["latent"] if h in commits and h not in named]
    events = [(commits[h]["timestamp"], f"`{h}` lands: {commits[h]['message']}") for h in named]
    if evidence.get("symptom_onset"):
        events.append((evidence["symptom_onset"], "Error rate jumps above baseline"))
    events += [(iso_z(incident.detected_at), "Alert fires"), (iso_z(resolved_at), "Incident resolved")]
    if incident.diagnosed_at and incident.diagnosed_at >= incident.detected_at:
        events.append((iso_z(incident.diagnosed_at), "Investigation completes"))
    events.sort(key=lambda e: parse_ts(e[0]))
    rows = "\n".join(f"| {parse_ts(t):%Y-%m-%d %H:%M} | {what} |" for t, what in events)

    finding = replay["finding"] if replay else "The cause was inferred from timing and has not been tested."
    actions = [step.rstrip(".") for step in diagnosis["suggested_next_steps"]]
    if replay and replay["status"] == "reproduced":
        actions.append("Keep the replay of this incident as a check on future changes")
    cleared = [f for f in (replay or {}).get("factors", [])
               if f["verdict"] == "no_effect" and f["kind"] == "commit"]
    ruled_out = "".join(f"\n- `{f['id']}` ({f['label']}): {f['reason']}" for f in cleared)
    sections = [
        f"# Postmortem: {incident.external_id} ({incident.service})",
        f"## Summary\n{incident.alert}. {finding}",
        f"## Timeline\nAll times are UTC.\n\n| Time | Event |\n|---|---|\n{rows}",
        f"## Root Cause\n{diagnosis['reasoning']}"
        + (f"\n\nChanges ruled out:\n{ruled_out}" if ruled_out else ""),
        f"## Impact\n{diagnosis['impact_summary']}",
        f"## Resolution\nMarked resolved at {parse_ts(iso_z(resolved_at)):%Y-%m-%d %H:%M} UTC. "
        "The record doesn't say which fix was deployed, so add that here.",
        "## Follow-up Action Items\n" + "\n".join(f"- [ ] {a}" for a in actions),
    ]
    return "\n\n".join(sections) + "\n"
