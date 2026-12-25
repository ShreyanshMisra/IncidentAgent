"""Agent loop tests against a scripted fake Claude client (no API key needed).

Covers the happy path, grounding rejections (invented commit, post-onset
commit, invented runbook), the missing-evidence policy, tool-error recovery,
the forced/nudged final turn, and the fallback diagnosis.
"""
import json
from datetime import datetime

import pytest
from fakes import FakeClient, message, text, tool_use

from app import agent
from app.config import settings
from app.db import SessionLocal, init_db
from app.models import Incident

DETECTED = "2026-07-07T14:05:00Z"

METRICS = ("get_service_metrics", {"service": "checkout-service"})
COMMITS = (
    "get_recent_commits",
    {"repo": "acme/checkout-service", "before": DETECTED, "window_minutes": 360},
)
RUNBOOKS = (
    "search_runbooks",
    {"query": "5xx errors connection pool exhaustion checkout", "service": "checkout-service"},
)
IMPACT = (
    "estimate_impact",
    {"service": "checkout-service", "error_rate": 0.124, "baseline_error_rate": 0.004,
     "window_minutes": 5},
)

REPLAY = ("replay_incident", {"service": "checkout-service"})
ALL = (METRICS, COMMITS, RUNBOOKS, IMPACT, REPLAY)


def diagnosis(**overrides) -> dict:
    base = {
        "likely_commit": "a1b2c3d",
        "confidence": "high",
        "reasoning": "Onset 14:00, two minutes after a1b2c3d removed the gateway timeout.",
        "runbook_used": "checkout-service-5xx.md",
        "impact_summary": "~240 users, ~$1,142 at risk.",
        "suggested_next_steps": ["Roll back a1b2c3d"],
    }
    base.update(overrides)
    return base


def investigate(*calls):
    return message(text("Investigating."), *(tool_use(n, i) for n, i in calls))


def submit(**overrides):
    return message(tool_use("submit_diagnosis", diagnosis(**overrides)))


@pytest.fixture
def incident_id():
    init_db()
    with SessionLocal() as db:
        row = Incident(
            external_id=f"TEST-{datetime.now().timestamp()}",
            service="checkout-service",
            repo="acme/checkout-service",
            alert="Elevated 5xx",
            severity="SEV1",
            detected_at=datetime(2026, 7, 7, 14, 5),
            signals_json="[]",
        )
        db.add(row)
        db.commit()
        return row.id


@pytest.fixture
def run(monkeypatch, incident_id):
    """run(script, model=...) -> (diagnosis, events, fake, stored incident)."""

    def _run(script, model="claude-sonnet-4-6"):
        fake = FakeClient(script)
        monkeypatch.setattr(agent, "get_client", lambda: fake)
        monkeypatch.setattr(settings, "anthropic_model", model)
        events = []
        with SessionLocal() as db:
            result = agent.analyze_incident(incident_id, db, on_event=events.append)
        with SessionLocal() as db:
            stored = db.get(Incident, incident_id)
            db.expunge(stored)
        return result, events, fake, stored

    return _run


def last_tool_results(fake, turn: int) -> list[dict]:
    """The tool_result blocks the agent sent back on request `turn` (0-based)."""
    content = fake.messages.requests[turn]["messages"][-1]["content"]
    return [b for b in content if b.get("type") == "tool_result"]


def test_happy_path_persists_diagnosis_and_evidence(run):
    result, events, fake, stored = run(
        [investigate(*ALL), submit()]
    )
    assert result["likely_commit"] == "a1b2c3d"
    assert stored.status == "diagnosed"
    assert stored.diagnosed_at is not None
    assert stored.diagnosis["runbook_used"] == "checkout-service-5xx.md"

    evidence = stored.evidence
    assert [c["name"] for c in evidence["tool_calls"]] == [
        "get_service_metrics", "get_recent_commits", "search_runbooks", "estimate_impact",
        "replay_incident",
    ]
    # Raw outputs are persisted, not just summaries.
    assert evidence["tool_calls"][1]["output"][1]["hash"] == "a1b2c3d"
    assert evidence["symptom_onset"] == "2026-07-07T14:00:00Z"
    assert evidence["usage"] == {
        "input_tokens": 200, "output_tokens": 100,
        "cache_read_input_tokens": 160, "cache_creation_input_tokens": 0,
    }
    assert evidence["iterations"] == 2 and evidence["fallback"] is False
    assert evidence["validation_rejections"] == []

    # Every tool event carries the tool_use id so the UI can pair them.
    started = [e for e in events if e["type"] == "tool_call_started"]
    results = [e for e in events if e["type"] == "tool_result"]
    assert {e["id"] for e in results} <= {e["id"] for e in started}
    assert all(e["id"] for e in started)


def test_same_tool_twice_in_one_turn_gets_distinct_ids(run):
    second = ("search_runbooks", {"query": "payments gateway timeout", "service": "checkout-service"})
    _, events, _, _ = run([investigate(*ALL, second), submit()])
    runbook_results = [e for e in events if e["type"] == "tool_result" and e["tool"] == "search_runbooks"]
    assert len(runbook_results) == 2
    assert runbook_results[0]["id"] != runbook_results[1]["id"]


def test_invented_commit_is_rejected_then_corrected(run):
    result, events, fake, stored = run(
        [
            investigate(*ALL),
            submit(likely_commit="deadbee"),
            submit(),
        ]
    )
    rejected = last_tool_results(fake, 2)
    assert rejected[0]["is_error"] is True
    assert "deadbee" in rejected[0]["content"] and "a1b2c3d" in rejected[0]["content"]
    assert any(e["type"] == "diagnosis_rejected" for e in events)
    assert result["likely_commit"] == "a1b2c3d"
    assert len(stored.evidence["validation_rejections"]) == 1


def test_commit_after_symptom_onset_is_rejected(run):
    _, _, fake, _ = run(
        [
            investigate(*ALL),
            submit(likely_commit="7d1e0f3"),  # landed 14:02, onset 14:00
            submit(),
        ]
    )
    assert "after symptom onset" in last_tool_results(fake, 2)[0]["content"]


def test_invented_runbook_is_rejected(run):
    _, _, fake, _ = run(
        [
            investigate(*ALL),
            submit(runbook_used="restart-everything.md"),
            submit(),
        ]
    )
    assert "restart-everything.md" in last_tool_results(fake, 2)[0]["content"]


def test_short_hash_and_runbook_without_extension_are_canonicalized(run):
    result, *_ = run(
        [
            investigate(*ALL),
            submit(likely_commit="A1B2C3D", runbook_used="checkout-service-5xx"),
        ]
    )
    assert result["likely_commit"] == "a1b2c3d"
    assert result["runbook_used"] == "checkout-service-5xx.md"


def test_missing_metrics_caps_confidence_and_requires_disclosure(run):
    bad_metrics = ("get_service_metrics", {"service": "ghost-service"})
    result, _, fake, stored = run(
        [
            investigate(bad_metrics, *ALL[1:]),
            submit(reasoning="a1b2c3d removed the timeout."),  # high + silent
            submit(
                confidence="medium",
                reasoning="Service metrics were unavailable, so onset is unconfirmed; "
                "a1b2c3d removed the gateway timeout.",
            ),
        ]
    )
    problems = last_tool_results(fake, 2)[0]["content"]
    assert "cannot be 'high'" in problems
    assert "must state explicitly" in problems
    assert result["confidence"] == "medium"
    assert stored.evidence["tool_calls"][0]["is_error"] is True


def test_tool_error_is_returned_to_model_for_recovery(run):
    pct_instead_of_fraction = (
        "estimate_impact",
        {"service": "checkout-service", "error_rate": 12.4, "baseline_error_rate": 0.4,
         "window_minutes": 5},
    )
    result, _, fake, stored = run(
        [
            investigate(METRICS, COMMITS, RUNBOOKS, REPLAY, pct_instead_of_fraction),
            investigate(IMPACT),
            submit(),
        ]
    )
    errored = last_tool_results(fake, 1)[-1]
    assert errored["is_error"] is True and "fraction" in errored["content"]
    assert result["confidence"] == "high"  # impact succeeded on retry
    assert [c["is_error"] for c in stored.evidence["tool_calls"]][-2:] == [True, False]


def test_final_turn_forces_submit_on_models_that_support_it(run):
    script = [investigate(METRICS)] * (agent.MAX_TOOL_ITERATIONS - 1)
    script.append(
        submit(
            likely_commit="unknown",
            confidence="low",
            runbook_used="none",
            reasoning="Commit and impact data are missing; the investigation ran out of turns.",
        )
    )
    result, events, fake, stored = run(script)
    final = fake.messages.requests[-1]
    assert final["tool_choice"] == {"type": "tool", "name": "submit_diagnosis"}
    assert "thinking" not in final  # forced tool_choice is incompatible with thinking
    assert "tool_choice" not in fake.messages.requests[-2]
    # The penultimate turn's tool results carry the explicit nudge.
    nudge = final["messages"][-1]["content"][-1]
    assert nudge["type"] == "text" and "submit_diagnosis now" in nudge["text"]
    assert result["likely_commit"] == "unknown"
    assert stored.evidence["forced_final_turn"] is True
    assert any(e["type"] == "notice" for e in events)


def test_end_turn_without_submit_gets_nudged(run):
    result, _, fake, _ = run(
        [
            investigate(*ALL),
            message(text("I think it's a1b2c3d.")),  # forgot to call the tool
            submit(),
        ]
    )
    nudge_request = fake.messages.requests[2]
    assert "submit_diagnosis now" in nudge_request["messages"][-1]["content"]
    assert nudge_request["tool_choice"]["name"] == "submit_diagnosis"
    assert result["likely_commit"] == "a1b2c3d"


def test_final_turn_ungrounded_submission_is_auto_corrected(run):
    script = [investigate(*ALL)] * (agent.MAX_TOOL_ITERATIONS - 1)
    script.append(submit(likely_commit="deadbee", runbook_used="made-up.md"))
    result, *_ = run(script)
    assert result["likely_commit"] == "a1b2c3d"  # the replay settles it
    assert result["runbook_used"] == "none"
    assert "Auto-corrected" in result["reasoning"]


def test_model_that_never_submits_gets_fallback_diagnosis(run):
    # Newer models reject forced tool_choice, so the loop can only nudge.
    script = [investigate(METRICS, COMMITS, IMPACT)] * agent.MAX_TOOL_ITERATIONS
    result, events, fake, stored = run(script, model="claude-opus-5-5")
    assert all("tool_choice" not in r for r in fake.messages.requests)
    assert result["likely_commit"] == "unknown"
    assert result["confidence"] == "low"
    assert stored.status == "diagnosed"
    assert stored.evidence["fallback"] is True
    assert "users affected" in result["impact_summary"]
    assert any(e["type"] == "diagnosis" and e.get("fallback") for e in events)


def test_diagnosis_without_a_replay_is_rejected(run):
    without = investigate(METRICS, COMMITS, RUNBOOKS, IMPACT)
    _, _, fake, _ = run([without, submit(), investigate(REPLAY), submit()])
    assert "have not replayed" in last_tool_results(fake, 2)[0]["content"]


@pytest.mark.parametrize("blamed", ["e4f5a6b", "unknown"])
def test_diagnosis_that_contradicts_the_replay_is_rejected(run, blamed):
    result, _, fake, _ = run([investigate(*ALL), submit(likely_commit=blamed), submit()])
    assert "a1b2c3d" in last_tool_results(fake, 2)[0]["content"]
    assert result["likely_commit"] == "a1b2c3d"


def test_refusal_after_the_replay_still_gives_its_finding(run):
    refusal = message(text(""))
    refusal.stop_reason = "refusal"
    result, _, _, stored = run([investigate(*ALL), refusal])
    assert result["likely_commit"] == "a1b2c3d"
    assert stored.evidence["fallback"] is True


def test_supports_forced_tool_choice():
    assert agent.supports_forced_tool_choice("claude-haiku-5-5")
    assert agent.supports_forced_tool_choice("claude-sonnet-4-6")
    assert agent.supports_forced_tool_choice("claude-opus-4-8")
    assert not agent.supports_forced_tool_choice("claude-opus-5-5")
    assert not agent.supports_forced_tool_choice("claude-sonnet-5-5")
    assert not agent.supports_forced_tool_choice("claude-fable-5-2")


def test_advisory_uses_diagnosis(run):
    _, _, _, stored = run([investigate(*ALL), submit()])
    assert "`a1b2c3d`" in stored.advisory_text
    assert "2026-07-07T14:05:00Z" in stored.advisory_text
    assert "+00:00" not in json.dumps(stored.to_dict())


def test_advisory_converts_markdown_and_quotes_every_line():
    from app.advisory import format_advisory_post

    row = Incident(external_id="X", service="s", repo="r", alert="a", severity="SEV3",
                   detected_at=datetime(2026, 7, 7, 14, 5))
    text_ = format_advisory_post(
        diagnosis(reasoning="1. **Onset:** at 14:00\n2. **Timing:** 13:58"), row
    )
    assert "> 1. *Onset:* at 14:00\n> 2. *Timing:* 13:58" in text_
    assert "**" not in text_
    assert text_.startswith(":large_yellow_circle:")
