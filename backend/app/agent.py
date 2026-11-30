"""Orchestrator: Claude tool-use loop that diagnoses a stored incident.

The loop always ends in a stored diagnosis:

* every submit_diagnosis is checked against what the tools actually returned
  in this run (grounding); a failing submission goes back to Claude as a tool
  error so it can correct itself in-loop;
* the last turn asks for the diagnosis explicitly (forcing the tool on models
  that support forced tool_choice), and if the model still doesn't submit, a
  low-confidence diagnosis is synthesized from the evidence gathered so far.

Everything the agent saw — tool inputs, raw outputs, rejections, token usage —
is persisted as `evidence_json` next to the diagnosis so a reviewer can check
every claim after the fact.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

import anthropic
from sqlalchemy.orm import Session

from . import tools
from .advisory import format_advisory_post, post_to_slack
from .config import settings
from .models import Incident
from .timeutil import iso_z, parse_ts, utcnow_naive

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 10
EVIDENCE_TOOLS = ("get_service_metrics", "estimate_impact")

TOOL_DEFINITIONS = [
    {
        "name": "get_service_metrics",
        "description": (
            "Fetch the affected service's error-rate, latency, and traffic time "
            "series around the incident window. Returns per-interval points with "
            "timestamps and a computed symptom_onset marker — the moment the error "
            "rate first crossed well above baseline. Call this early to pin down "
            "*when* symptoms actually began, so you can correlate onset with a "
            "specific deploy/commit timestamp rather than the alert time. Rates "
            "are reported in percent (error_rate_pct)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "service": {
                    "type": "string",
                    "description": "The affected service name, e.g. 'checkout-service'",
                },
            },
            "required": ["service"],
        },
    },
    {
        "name": "get_recent_commits",
        "description": (
            "List commits to a repository within a time window before the alert, "
            "most recent first. Each commit includes its changed files and a "
            "unified diff ('patch'). Call this to find deploys/changes that could "
            "have caused the incident, and read the diff to judge whether the "
            "change could actually produce the symptoms."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "repo": {
                    "type": "string",
                    "description": "Repository, e.g. 'acme/checkout-service'",
                },
                "before": {
                    "type": "string",
                    "description": "ISO 8601 timestamp; usually the alert detection time",
                },
                "window_minutes": {
                    "type": "integer",
                    "description": "How far back to look, in minutes (e.g. 360)",
                },
            },
            "required": ["repo", "before", "window_minutes"],
        },
    },
    {
        "name": "search_runbooks",
        "description": (
            "Search the team's markdown runbooks by keyword relevance. Returns the "
            "best-matching runbooks with their full remediation content. Call this "
            "to find the documented mitigation steps for the failure mode."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Free-text description of the symptoms/failure mode",
                },
                "service": {
                    "type": "string",
                    "description": "The affected service name, e.g. 'checkout-service'",
                },
            },
            "required": ["query", "service"],
        },
    },
    {
        "name": "estimate_impact",
        "description": (
            "Estimate affected users, failed requests/events, and dollar impact "
            "for the incident window from traffic data. Returns the arithmetic "
            "used, so the estimate is explainable. Rates are FRACTIONS between 0 "
            "and 1: divide get_service_metrics' error_rate_pct by 100."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "service": {"type": "string"},
                "error_rate": {
                    "type": "number",
                    "description": "Observed error rate as a fraction, e.g. 0.124 for 12.4%",
                },
                "baseline_error_rate": {
                    "type": "number",
                    "description": "Normal error rate as a fraction, e.g. 0.004 for 0.4%",
                },
                "window_minutes": {
                    "type": "integer",
                    "description": "Incident duration so far in minutes (onset to now), >= 1",
                },
            },
            "required": ["service", "error_rate", "baseline_error_rate", "window_minutes"],
        },
    },
    {
        "name": "submit_diagnosis",
        "description": (
            "Submit the final structured diagnosis. Call this exactly once, after "
            "you have investigated metrics, commits, runbooks, and impact. This "
            "ends the investigation. The submission is checked against the tool "
            "results from this investigation; if it is rejected, fix the listed "
            "problems and call it again."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "likely_commit": {
                    "type": "string",
                    "description": (
                        "Hash of the most likely offending commit, exactly as returned "
                        "by get_recent_commits, or 'unknown' if no commit is implicated"
                    ),
                },
                "confidence": {
                    "type": "string",
                    "enum": ["high", "medium", "low"],
                },
                "reasoning": {
                    "type": "string",
                    "description": "Step-by-step reasoning linking evidence to the conclusion",
                },
                "runbook_used": {
                    "type": "string",
                    "description": (
                        "Filename of the runbook the mitigation is based on, exactly as "
                        "returned by search_runbooks, or 'none'"
                    ),
                },
                "impact_summary": {
                    "type": "string",
                    "description": "Affected users + dollar impact, with the math briefly restated",
                },
                "suggested_next_steps": {
                    "type": "array",
                    "items": {"type": "string"},
                },
            },
            "required": [
                "likely_commit",
                "confidence",
                "reasoning",
                "runbook_used",
                "impact_summary",
                "suggested_next_steps",
            ],
            "additionalProperties": False,
        },
    },
]

SYSTEM_PROMPT = """\
You are an autonomous incident-response agent for an e-commerce platform.

Given a production alert, investigate step by step:
1. Pull the service metrics to establish when symptoms actually began (the
   symptom onset), which is often earlier than when the alert fired. Note the
   onset timestamp and what the series shows (error rate, latency, traffic,
   and any dependency or capacity metrics).
2. Pull recent commits to the affected service's repository. Read each
   candidate's diff. A commit is only the likely cause if BOTH hold:
   - timing: it landed before symptom onset, close enough to plausibly
     explain it (a commit after onset cannot be the cause);
   - mechanism: its diff could produce the observed symptoms.
   Recent commits that are harmless (copy changes, logging, flags that default
   off, test-only changes) are not causes, however close in time.
3. Search the runbooks for the documented failure mode and cite the specific
   runbook your mitigation advice comes from.
4. Estimate user and dollar impact for the incident window using the traffic
   data, and restate the math so it is explainable. Rates passed to
   estimate_impact are fractions (12.4% -> 0.124).

Not every incident is caused by a deploy. If the evidence points elsewhere —
a downstream dependency failing while our traffic is flat, a traffic surge
saturating capacity, a provider outage — say so and set likely_commit to
"unknown". Blaming an innocent commit sends responders down the wrong path,
which is worse than saying you don't know.

Confidence rubric:
- high: onset aligns tightly with a specific commit AND its diff explains the
  symptoms, with metrics, commits, and impact data all available. For a
  non-deploy cause: the metrics clearly show the alternative mechanism.
- medium: the evidence is consistent but partial — e.g. the timing fits but
  the diff only plausibly explains the symptoms, or one data source is weak.
- low: key evidence is missing (metrics, commits, or traffic data unavailable
  or erroring), or several explanations remain open.
If any tool errored or returned no data, you may not claim high confidence,
and your reasoning must say explicitly which evidence was unavailable.

When your investigation is complete, call submit_diagnosis exactly once.
Cite only commit hashes returned by get_recent_commits and runbook filenames
returned by search_runbooks (or "unknown" / "none") — never invent them.
"""

FINAL_TURN_NUDGE = (
    "You are out of investigation turns. Call submit_diagnosis now with your "
    "best assessment from the evidence gathered so far. If evidence is missing "
    "or inconclusive, use likely_commit 'unknown' and low confidence, and say "
    "what is missing in the reasoning."
)

_MISSING_EVIDENCE_WORDS = (
    "missing", "unavailable", "not available", "no metrics", "no data",
    "could not", "couldn't", "unable", "error", "failed", "incomplete",
    "lack", "without",
)

# --- shared client ---------------------------------------------------------

_client: anthropic.Anthropic | None = None
_client_lock = threading.Lock()


def get_client() -> anthropic.Anthropic:
    """One process-wide client (connection pool + retry policy), built lazily."""
    global _client
    with _client_lock:
        if _client is None:
            _client = anthropic.Anthropic(
                api_key=settings.anthropic_api_key or None,
                timeout=settings.anthropic_timeout_seconds,
                max_retries=settings.anthropic_max_retries,
            )
        return _client


def supports_forced_tool_choice(model: str) -> bool:
    """Forced tool_choice works on the Claude 4.x models (with thinking off).

    Newer models (Opus 5.5, Sonnet 5.5, Fable 5.1+) reject a forced
    tool_choice outright, so for those the final turn relies on the explicit
    nudge plus the server-side fallback diagnosis.
    """
    return re.search(r"claude-[a-z]+-4-\d", model) is not None


# --- run state & grounding -------------------------------------------------

@dataclass
class RunState:
    """What the tools returned in this run — the ground truth for validation."""

    commits: dict[str, dict] = field(default_factory=dict)
    runbooks: dict[str, dict] = field(default_factory=dict)
    succeeded: set[str] = field(default_factory=set)
    errored: set[str] = field(default_factory=set)
    symptom_onset: str | None = None
    tool_calls: list[dict] = field(default_factory=list)
    rejections: list[dict] = field(default_factory=list)

    def record(self, name: str, output, is_error: bool) -> None:
        if is_error:
            self.errored.add(name)
            return
        self.succeeded.add(name)
        if name == "get_recent_commits":
            items = output if isinstance(output, list) else output.get("commits", [])
            for commit in items:
                self.commits[commit["hash"]] = commit
        elif name == "search_runbooks":
            for hit in output:
                self.runbooks[hit["runbook"]] = hit
        elif name == "get_service_metrics":
            onset = output.get("symptom_onset")
            self.symptom_onset = onset["timestamp"] if onset else None

    def missing_evidence(self) -> list[str]:
        """Evidence tools that never returned data in this run."""
        return [name for name in EVIDENCE_TOOLS if name not in self.succeeded]


def _match_commit(value: str, known: dict[str, dict]) -> str | None:
    v = value.strip().lower()
    for hash_ in known:
        h = hash_.lower()
        if v == h or (len(v) >= 7 and (h.startswith(v) or v.startswith(h))):
            return hash_
    return None


def _match_runbook(value: str, known: dict[str, dict]) -> str | None:
    v = value.strip().strip("`").lower()
    for name in known:
        if v in (name.lower(), name.lower().removesuffix(".md")):
            return name
    return None


def validate_diagnosis(diagnosis: dict, state: RunState) -> tuple[dict, list[str]]:
    """Check a submission against this run's tool results.

    Returns (normalized_diagnosis, problems). Normalization canonicalizes a
    grounded commit/runbook to the exact value the tools returned.
    """
    diag = dict(diagnosis)
    problems: list[str] = []

    commit = (diag.get("likely_commit") or "").strip()
    if commit.lower() in ("", "unknown", "none", "n/a"):
        diag["likely_commit"] = "unknown"
    else:
        match = _match_commit(commit, state.commits)
        if match is None:
            seen = ", ".join(state.commits) or "none"
            problems.append(
                f"likely_commit {commit!r} was not returned by get_recent_commits in "
                f"this investigation (returned: {seen}). Cite one of those hashes "
                "or use 'unknown'."
            )
        else:
            diag["likely_commit"] = match
            onset = state.symptom_onset
            landed = state.commits[match].get("timestamp")
            if onset and landed and parse_ts(landed) > parse_ts(onset):
                problems.append(
                    f"likely_commit {match} landed at {landed}, after symptom onset "
                    f"at {onset}, so it cannot have caused the incident. Pick a "
                    "commit that precedes onset or use 'unknown'."
                )

    runbook = (diag.get("runbook_used") or "").strip()
    if runbook.lower() in ("", "none", "n/a"):
        diag["runbook_used"] = "none"
    else:
        match = _match_runbook(runbook, state.runbooks)
        if match is None:
            seen = ", ".join(state.runbooks) or "none"
            problems.append(
                f"runbook_used {runbook!r} was not returned by search_runbooks in "
                f"this investigation (returned: {seen}). Cite one of those or 'none'."
            )
        else:
            diag["runbook_used"] = match

    missing = state.missing_evidence()
    if missing:
        if diag.get("confidence") == "high":
            problems.append(
                f"Evidence is missing ({', '.join(missing)} did not return data), "
                "so confidence cannot be 'high'. Use 'medium' or 'low'."
            )
        reasoning = (diag.get("reasoning") or "").lower()
        if not any(word in reasoning for word in _MISSING_EVIDENCE_WORDS):
            problems.append(
                f"The reasoning must state explicitly that evidence was unavailable "
                f"({', '.join(missing)} did not return data) and how that limits "
                "the conclusion."
            )
    return diag, problems


def _auto_correct(diag: dict, problems: list[str], state: RunState) -> dict:
    """Last-turn fallback: make an ungrounded submission safe instead of failing."""
    fixed = dict(diag)
    notes = []
    if fixed["likely_commit"] != "unknown" and (
        fixed["likely_commit"] not in state.commits
        or any("cannot have caused" in p for p in problems)
    ):
        notes.append(f"likely_commit {fixed['likely_commit']!r} was ungrounded")
        fixed["likely_commit"] = "unknown"
    if fixed["runbook_used"] != "none" and fixed["runbook_used"] not in state.runbooks:
        notes.append(f"runbook_used {fixed['runbook_used']!r} was ungrounded")
        fixed["runbook_used"] = "none"
    missing = state.missing_evidence()
    if missing:
        fixed["confidence"] = "low"
        notes.append(f"missing evidence: {', '.join(missing)}")
    if notes:
        fixed["reasoning"] = (
            f"{fixed.get('reasoning', '').strip()}\n\n"
            f"[Auto-corrected by the grounding validator: {'; '.join(notes)}.]"
        )
    return fixed


def _fallback_diagnosis(state: RunState) -> dict:
    """Synthesized when the model never submits — a safe, honest placeholder."""
    runbook = next(iter(state.runbooks), "none")
    impact = next(
        (c["output"] for c in reversed(state.tool_calls)
         if c["name"] == "estimate_impact" and not c["is_error"]),
        None,
    )
    if impact:
        impact_summary = (
            f"~{impact['affected_users']:,} users affected, "
            f"~${impact['estimated_dollar_impact_usd']:,.0f} at risk "
            f"({impact['math']['estimated_dollar_impact']})."
        )
    else:
        impact_summary = "Impact not estimated: the investigation ended before impact data was gathered."
    tools_run = ", ".join(sorted(state.succeeded)) or "none"
    return {
        "likely_commit": "unknown",
        "confidence": "low",
        "reasoning": (
            "The agent did not submit a diagnosis within its turn budget, so this "
            "is a placeholder built from the evidence it gathered (tools that "
            f"returned data: {tools_run}). No commit is implicated; treat this "
            "incident as undiagnosed."
        ),
        "runbook_used": runbook,
        "impact_summary": impact_summary,
        "suggested_next_steps": [
            "Investigate manually starting from the Evidence panel's tool trace.",
            "Re-run the analysis once more data is available.",
        ],
    }


# --- tool execution --------------------------------------------------------

def _execute_tool(
    name: str, tool_input: dict, anchor: datetime | None = None
) -> tuple[str, bool]:
    """Run a tool, returning (json_result, is_error).

    `anchor` (the incident's detection time) re-anchors fixture metrics and
    commits on live-triggered incidents (Sentry / GitHub webhooks).
    """
    try:
        if name == "get_service_metrics":
            result = tools.get_service_metrics(service=tool_input["service"], anchor=anchor)
        elif name == "get_recent_commits":
            result = tools.get_recent_commits(
                repo=tool_input["repo"],
                before=parse_ts(tool_input["before"]),
                window_minutes=int(tool_input["window_minutes"]),
                anchor=anchor,
            )
        elif name == "search_runbooks":
            result = tools.search_runbooks(
                query=tool_input["query"], service=tool_input["service"]
            )
        elif name == "estimate_impact":
            result = tools.estimate_impact(
                service=tool_input["service"],
                error_rate=float(tool_input["error_rate"]),
                baseline_error_rate=float(tool_input["baseline_error_rate"]),
                window_minutes=int(tool_input["window_minutes"]),
            )
        else:
            return f"Unknown tool: {name}", True
    except Exception as exc:  # surface tool errors to the model, not the API
        return f"Error: {exc}", True
    return json.dumps(result), False


def _summarize_tool_result(name: str, content: str, is_error: bool) -> str:
    """One-line human summary of a tool result, for the live event stream."""
    if is_error:
        return content
    result = json.loads(content)
    if name == "get_service_metrics":
        onset = result.get("symptom_onset")
        if onset:
            return f"symptoms began {onset['timestamp']} (error rate {onset['error_rate_pct']}%)"
        return "metrics retrieved: no clear spike in the window"
    if name == "get_recent_commits":
        if isinstance(result, dict):  # empty-window note
            return result.get("note", "no commits in the window")
        if not result:
            return "no commits in the window"
        top = result[0]
        return f"{len(result)} commit(s) in window; most recent {top['hash']}: “{top['message'][:70]}”"
    if name == "search_runbooks":
        if not result:
            return "no matching runbooks"
        return "matched: " + ", ".join(f"{r['runbook']} ({r['score']})" for r in result)
    if name == "estimate_impact":
        if result.get("note"):
            return f"~{result['failed_requests']:,} failed {result['failed_event_label']}"
        return (
            f"~{result['affected_users']:,} users affected, "
            f"~${result['estimated_dollar_impact_usd']:,.0f} at risk"
        )
    return "done"


def _parse_output(content: str, is_error: bool):
    if is_error:
        return content
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return content


def _add_usage(total: dict, usage) -> None:
    if usage is None:
        return
    for key in total:
        total[key] += getattr(usage, key, 0) or 0


# --- the loop --------------------------------------------------------------

def analyze_incident(incident_id: int, db: Session, on_event=None) -> dict:
    """Run the Claude tool-use loop for one incident and persist the diagnosis.

    `on_event` (optional) receives dict events as the agent works — text
    narration deltas and real tool-call events from the API response stream —
    so callers can relay them to a UI (see streams.py / the SSE endpoint).
    """
    emit = on_event or (lambda event: None)
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise LookupError(f"Incident {incident_id} not found")

    anchor = incident.detected_at.replace(tzinfo=UTC)
    client = get_client()
    model = settings.anthropic_model
    can_force = supports_forced_tool_choice(model)

    incident_brief = json.dumps(
        {
            "external_id": incident.external_id,
            "service": incident.service,
            "repo": incident.repo,
            "alert": incident.alert,
            "severity": incident.severity,
            "detected_at": iso_z(incident.detected_at),
            "signals": incident.signals,
        },
        indent=2,
    )
    messages: list[dict] = [
        {
            "role": "user",
            "content": (
                "A production alert just fired. Investigate and diagnose it.\n\n"
                f"```json\n{incident_brief}\n```"
            ),
        }
    ]

    started = time.monotonic()
    started_at = datetime.now(UTC)
    usage = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    state = RunState()
    diagnosis: dict | None = None
    forced_final_turn = False
    nudged = False
    iterations = 0

    emit({"type": "start", "incident": incident.external_id, "model": model})

    for i in range(MAX_TOOL_ITERATIONS):
        iterations = i + 1
        final_turn = i == MAX_TOOL_ITERATIONS - 1 or nudged
        nudged = False
        request = {
            "model": model,
            "max_tokens": 8000,
            # cache_control on the last system block caches the (stable) tools +
            # system prefix, so each iteration re-reads it instead of re-billing
            # it. Verify with usage.cache_read_input_tokens.
            "system": [
                {"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}
            ],
            "tools": TOOL_DEFINITIONS,
            "messages": messages,
        }
        if final_turn and can_force:
            # Forced tool_choice is incompatible with thinking on these models.
            request["tool_choice"] = {"type": "tool", "name": "submit_diagnosis"}
            forced_final_turn = True
        else:
            request["thinking"] = {"type": "adaptive"}
        if final_turn:
            emit({"type": "notice", "text": "Final turn: asking the agent to submit its diagnosis"})

        # Stream each iteration so tool calls surface the moment the model
        # starts them, and its narration arrives token by token.
        with client.messages.stream(**request) as stream:
            for event in stream:
                if event.type == "text":
                    emit({"type": "text", "text": event.text})
                elif (
                    event.type == "content_block_start"
                    and event.content_block.type == "tool_use"
                ):
                    emit(
                        {
                            "type": "tool_call_started",
                            "id": event.content_block.id,
                            "tool": event.content_block.name,
                        }
                    )
            response = stream.get_final_message()
        _add_usage(usage, response.usage)

        tool_use_blocks = [b for b in response.content if b.type == "tool_use"]
        messages.append({"role": "assistant", "content": response.content})
        if not tool_use_blocks:
            if response.stop_reason == "pause_turn":
                continue
            # Ended its turn without submitting: ask once more, explicitly.
            messages.append({"role": "user", "content": FINAL_TURN_NUDGE})
            nudged = True
            continue

        tool_results: list[dict] = []
        for block in tool_use_blocks:
            logger.info("Tool call: %s(%s)", block.name, block.input)
            emit({"type": "tool_call", "id": block.id, "tool": block.name, "input": block.input})

            if block.name == "submit_diagnosis":
                candidate, problems = validate_diagnosis(block.input, state)
                if problems and not final_turn:
                    state.rejections.append({"submitted": block.input, "problems": problems})
                    emit({"type": "diagnosis_rejected", "id": block.id, "problems": problems})
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": "Diagnosis rejected:\n- " + "\n- ".join(problems),
                            "is_error": True,
                        }
                    )
                    continue
                if problems:  # final turn: accept a corrected version
                    state.rejections.append(
                        {"submitted": block.input, "problems": problems, "auto_corrected": True}
                    )
                    candidate = _auto_correct(candidate, problems, state)
                diagnosis = candidate
                emit({"type": "diagnosis", "id": block.id, "diagnosis": diagnosis})
                tool_results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": "Diagnosis recorded."}
                )
                continue

            t0 = time.monotonic()
            content, is_error = _execute_tool(block.name, block.input, anchor=anchor)
            output = _parse_output(content, is_error)
            state.record(block.name, output, is_error)
            state.tool_calls.append(
                {
                    "id": block.id,
                    "name": block.name,
                    "input": block.input,
                    "output": output,
                    "is_error": is_error,
                    "duration_ms": round((time.monotonic() - t0) * 1000),
                }
            )
            emit(
                {
                    "type": "tool_result",
                    "id": block.id,
                    "tool": block.name,
                    "is_error": is_error,
                    "summary": _summarize_tool_result(block.name, content, is_error),
                }
            )
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": content,
                    "is_error": is_error,
                }
            )

        if diagnosis is not None:
            break
        if i == MAX_TOOL_ITERATIONS - 2:
            # Next turn is the last: say so in the same user message.
            tool_results.append({"type": "text", "text": FINAL_TURN_NUDGE})
        messages.append({"role": "user", "content": tool_results})

    fallback = diagnosis is None
    if fallback:
        diagnosis = _fallback_diagnosis(state)
        emit({"type": "diagnosis", "id": None, "diagnosis": diagnosis, "fallback": True})

    finished_at = datetime.now(UTC)
    evidence = {
        "model": model,
        "started_at": iso_z(started_at),
        "finished_at": iso_z(finished_at),
        "duration_ms": round((time.monotonic() - started) * 1000),
        "iterations": iterations,
        "usage": usage,
        "forced_final_turn": forced_final_turn,
        "fallback": fallback,
        "symptom_onset": state.symptom_onset,
        "tool_calls": state.tool_calls,
        "validation_rejections": state.rejections,
    }

    incident.status = "diagnosed"
    incident.diagnosis_json = json.dumps(diagnosis)
    incident.evidence_json = json.dumps(evidence)
    incident.diagnosed_at = finished_at.replace(tzinfo=None)
    # Generate the Slack-style advisory from the diagnosis (pure formatting,
    # no extra API call). Delivered to Slack only if a webhook is configured.
    incident.advisory_text = format_advisory_post(diagnosis, incident)
    post_to_slack(incident.advisory_text)
    db.commit()
    db.refresh(incident)
    return diagnosis


# --- postmortem ------------------------------------------------------------

POSTMORTEM_SYSTEM_PROMPT = """\
You write blameless engineering postmortems. Given an incident record —
original alert, the agent's diagnosis, key evidence, the advisory that was
posted, and resolution time — produce a complete postmortem document in
Markdown.

Use exactly these sections, in this order:
# Postmortem: <incident id> — <one-line title>
## Summary
## Timeline
## Root Cause
## Impact
## Resolution
## Follow-up Action Items

Guidelines:
- Timeline: a Markdown table of timestamp → event, using only timestamps
  present in the record (offending commit, symptom onset, detection,
  diagnosis, resolution). Do not invent times.
- If the diagnosis names no commit (likely_commit "unknown"), do not imply a
  deploy caused the incident; describe the cause the evidence supports.
- Impact: restate the user/dollar estimates and the math behind them.
- Follow-up Action Items: a Markdown checkbox list; each item should be
  concrete and assignable.
- Blameless tone: name commits, not people. Refer to authors by role
  ("the change author"), never by email/name.
- Base everything on the provided record; do not fabricate details.

Respond with only the Markdown document — no preamble.
"""


def _evidence_summary(incident: Incident) -> dict:
    """Compact, factual excerpt of the stored evidence for the postmortem."""
    evidence = incident.evidence or {}
    diagnosis = incident.diagnosis or {}
    summary: dict = {"symptom_onset": evidence.get("symptom_onset")}
    commit = diagnosis.get("likely_commit")
    for call in evidence.get("tool_calls", []):
        if call["name"] == "get_recent_commits" and not call["is_error"]:
            items = call["output"] if isinstance(call["output"], list) else []
            for c in items:
                if c["hash"] == commit:
                    summary["offending_commit"] = {
                        "hash": c["hash"],
                        "timestamp": c["timestamp"],
                        "message": c["message"],
                        "files_changed": c.get("files_changed", []),
                    }
    return summary


def generate_postmortem(incident_id: int, db: Session, on_event=None) -> str:
    """Draft a postmortem for a diagnosed incident and mark it resolved.

    Streams the markdown via `on_event` (optional) so callers can relay it to a
    UI token by token. The incident is only marked resolved after the draft
    succeeds — if the model call fails, the incident stays 'diagnosed' and the
    resolve action can simply be retried (no half-resolved state).
    """
    emit = on_event or (lambda event: None)
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise LookupError(f"Incident {incident_id} not found")
    if incident.diagnosis is None:
        raise ValueError("Incident has no diagnosis yet; analyze it first")

    # Choose the resolution time up front so it can appear in the postmortem
    # timeline, but don't persist it until the draft is in hand.
    resolved_at = utcnow_naive()

    record = json.dumps(
        {
            "external_id": incident.external_id,
            "service": incident.service,
            "repo": incident.repo,
            "severity": incident.severity,
            "alert": incident.alert,
            "detected_at": iso_z(incident.detected_at),
            "diagnosed_at": iso_z(incident.diagnosed_at),
            "resolved_at": iso_z(resolved_at),
            "signals": incident.signals,
            "diagnosis": incident.diagnosis,
            "evidence": _evidence_summary(incident),
            "advisory_post": incident.advisory_text,
        },
        indent=2,
    )

    emit({"type": "start", "incident": incident.external_id})

    parts: list[str] = []
    with get_client().messages.stream(
        model=settings.anthropic_model,
        max_tokens=4000,
        thinking={"type": "adaptive"},
        system=POSTMORTEM_SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": f"Write the postmortem for this incident record:\n\n```json\n{record}\n```",
            }
        ],
    ) as stream:
        for event in stream:
            if event.type == "text":
                parts.append(event.text)
                emit({"type": "text", "text": event.text})
        response = stream.get_final_message()

    markdown = "".join(parts).strip()
    if not markdown:  # fall back to the assembled message if no text deltas
        markdown = "\n".join(b.text for b in response.content if b.type == "text").strip()
    if not markdown:
        raise RuntimeError(
            f"Postmortem generation returned no text (stop_reason={response.stop_reason!r})"
        )

    # Draft succeeded — now commit the resolution and the postmortem together.
    incident.status = "resolved"
    incident.resolved_at = resolved_at
    incident.postmortem_markdown = markdown
    db.commit()
    db.refresh(incident)
    emit({"type": "postmortem", "markdown": markdown})
    return markdown
