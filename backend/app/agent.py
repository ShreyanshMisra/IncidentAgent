"""Orchestrator: Claude tool-use loop that diagnoses a stored incident."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import anthropic
from sqlalchemy.orm import Session

from . import tools
from .advisory import format_advisory_post, post_to_slack
from .config import settings
from .models import Incident

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 10

TOOL_DEFINITIONS = [
    {
        "name": "get_service_metrics",
        "description": (
            "Fetch the affected service's error-rate, latency, and traffic time "
            "series around the incident window. Returns per-interval points with "
            "timestamps and a computed symptom_onset marker — the moment the error "
            "rate first crossed well above baseline. Call this early to pin down "
            "*when* symptoms actually began, so you can correlate onset with a "
            "specific deploy/commit timestamp rather than the alert time."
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
            "most recent first. Call this to find deploys/changes that could have "
            "caused the incident."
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
            "Estimate affected users and dollar impact for the incident window from "
            "traffic data. Returns the arithmetic used, so the estimate is explainable."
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
                    "description": "Normal error rate as a fraction, e.g. 0.004",
                },
                "window_minutes": {"type": "integer"},
            },
            "required": ["service", "error_rate", "baseline_error_rate", "window_minutes"],
        },
    },
    {
        "name": "submit_diagnosis",
        "description": (
            "Submit the final structured diagnosis. Call this exactly once, after "
            "you have investigated commits, runbooks, and impact. This ends the "
            "investigation."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "likely_commit": {
                    "type": "string",
                    "description": "Hash of the most likely offending commit (or 'unknown')",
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
                    "description": "Filename of the runbook the mitigation is based on",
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
   onset timestamp and what the series shows (error rate, latency, traffic).
2. Pull recent commits to the affected service's repository and identify which
   change most plausibly caused the symptoms — the deploy whose timestamp most
   closely precedes symptom onset and whose changed files could produce the
   observed signals.
3. Search the runbooks for the documented failure mode and cite the specific
   runbook your mitigation advice comes from.
4. Estimate user and dollar impact for the incident window using the traffic
   data, and restate the math so it is explainable.

Reason about evidence explicitly: a commit is only "likely offending" if its
timing precedes symptom onset and its changes could produce the symptoms. Use
the metrics to make that timing argument concrete (e.g. "onset at 14:00, two
minutes after the 13:58 deploy").

When your investigation is complete, call submit_diagnosis exactly once with
your structured conclusion. Do not fabricate commits or runbooks — only cite
what the tools returned.
"""


def _execute_tool(
    name: str, tool_input: dict, anchor: datetime | None = None
) -> tuple[str, bool]:
    """Run a tool, returning (json_result, is_error).

    `anchor` (the incident's detection time) is passed to get_service_metrics so
    anchor-based metric profiles (live GitHub incidents) synthesize their series
    around the actual incident time.
    """
    try:
        if name == "get_service_metrics":
            result = tools.get_service_metrics(
                service=tool_input["service"], anchor=anchor
            )
        elif name == "get_recent_commits":
            result = tools.get_recent_commits(
                repo=tool_input["repo"],
                before=datetime.fromisoformat(
                    tool_input["before"].replace("Z", "+00:00")
                ),
                window_minutes=int(tool_input["window_minutes"]),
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
            return (
                f"symptoms began {onset['timestamp']} "
                f"(error rate {onset['error_rate_pct']}%)"
            )
        return "metrics retrieved — no clear spike in the window"
    if name == "get_recent_commits":
        if isinstance(result, dict):  # empty-window note
            return result.get("note", "no commits in the window")
        if not result:
            return "no commits in the window"
        top = result[0]
        return (
            f"{len(result)} commit(s) in window — most recent "
            f"{top['hash']}: “{top['message'][:70]}”"
        )
    if name == "search_runbooks":
        if not result:
            return "no matching runbooks"
        names = ", ".join(f"{r['runbook']} ({r['score']})" for r in result)
        return f"matched: {names}"
    if name == "estimate_impact":
        return (
            f"~{result['affected_users']:,} users affected, "
            f"~${result['estimated_dollar_impact_usd']:,.0f} at risk"
        )
    return "done"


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

    # detected_at is stored naive-UTC; make it tz-aware so anchored metric
    # profiles synthesize their series around the real incident time.
    anchor = incident.detected_at.replace(tzinfo=timezone.utc)

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None)

    incident_brief = json.dumps(
        {
            "external_id": incident.external_id,
            "service": incident.service,
            "repo": incident.repo,
            "alert": incident.alert,
            "severity": incident.severity,
            "detected_at": incident.detected_at.isoformat() + "Z",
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

    emit(
        {
            "type": "start",
            "incident": incident.external_id,
            "model": settings.anthropic_model,
        }
    )

    diagnosis: dict | None = None
    for _ in range(MAX_TOOL_ITERATIONS):
        # Stream each iteration so tool calls surface the moment the model
        # starts them, and its narration arrives token by token.
        with client.messages.stream(
            model=settings.anthropic_model,
            max_tokens=8000,
            thinking={"type": "adaptive"},
            # cache_control on the last system block caches the (stable) tools +
            # system prefix, so each loop iteration re-reads it instead of
            # re-billing it. Verify with usage.cache_read_input_tokens — the
            # prefix must clear the model's minimum cacheable size to take.
            system=[
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            tools=TOOL_DEFINITIONS,
            messages=messages,
        ) as stream:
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
                            "tool": event.content_block.name,
                        }
                    )
            response = stream.get_final_message()

        tool_use_blocks = [b for b in response.content if b.type == "tool_use"]
        if not tool_use_blocks:
            if response.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            break  # end_turn without submit_diagnosis — handled below

        messages.append({"role": "assistant", "content": response.content})

        tool_results = []
        for block in tool_use_blocks:
            logger.info("Tool call: %s(%s)", block.name, block.input)
            emit({"type": "tool_call", "tool": block.name, "input": block.input})
            if block.name == "submit_diagnosis":
                diagnosis = block.input
                emit({"type": "diagnosis", "diagnosis": diagnosis})
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": "Diagnosis recorded.",
                    }
                )
            else:
                content, is_error = _execute_tool(
                    block.name, block.input, anchor=anchor
                )
                emit(
                    {
                        "type": "tool_result",
                        "tool": block.name,
                        "is_error": is_error,
                        "summary": _summarize_tool_result(
                            block.name, content, is_error
                        ),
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
        messages.append({"role": "user", "content": tool_results})

        if diagnosis is not None:
            break

    if diagnosis is None:
        raise RuntimeError(
            "Agent finished without submitting a diagnosis "
            f"(stop_reason={response.stop_reason!r})"
        )

    incident.status = "diagnosed"
    incident.diagnosis_json = json.dumps(diagnosis)
    # Generate the Slack-style advisory from the diagnosis (pure formatting,
    # no extra API call). Delivered to Slack only if a webhook is configured.
    incident.advisory_text = format_advisory_post(diagnosis, incident)
    post_to_slack(incident.advisory_text)
    db.commit()
    db.refresh(incident)
    return diagnosis


POSTMORTEM_SYSTEM_PROMPT = """\
You write blameless engineering postmortems. Given an incident record —
original alert, the agent's diagnosis, the advisory that was posted, and
resolution time — produce a complete postmortem document in Markdown.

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
  present in the record (detection, offending commit, resolution). Do not
  invent times.
- Impact: restate the user/dollar estimates and the math behind them.
- Follow-up Action Items: a Markdown checkbox list; each item should be
  concrete and assignable.
- Blameless tone: name commits, not people. Refer to authors by role
  ("the change author"), never by email/name.
- Base everything on the provided record; do not fabricate details.

Respond with only the Markdown document — no preamble.
"""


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
        raise ValueError("Incident has no diagnosis yet — analyze it first")

    # Choose the resolution time up front so it can appear in the postmortem
    # timeline, but don't persist it until the draft is in hand.
    resolved_at = datetime.now(timezone.utc).replace(tzinfo=None)

    record = json.dumps(
        {
            "external_id": incident.external_id,
            "service": incident.service,
            "repo": incident.repo,
            "severity": incident.severity,
            "alert": incident.alert,
            "detected_at": incident.detected_at.isoformat() + "Z",
            "resolved_at": resolved_at.isoformat() + "Z",
            "signals": incident.signals,
            "diagnosis": incident.diagnosis,
            "advisory_post": incident.advisory_text,
        },
        indent=2,
    )

    emit({"type": "start", "incident": incident.external_id})

    client = anthropic.Anthropic(api_key=settings.anthropic_api_key or None)
    parts: list[str] = []
    with client.messages.stream(
        model=settings.anthropic_model,
        max_tokens=4000,
        thinking={"type": "adaptive"},
        system=POSTMORTEM_SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": (
                    "Write the postmortem for this incident record:\n\n"
                    f"```json\n{record}\n```"
                ),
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
        markdown = "\n".join(
            b.text for b in response.content if b.type == "text"
        ).strip()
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
