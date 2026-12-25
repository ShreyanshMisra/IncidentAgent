"""Seed the database with the sample incidents from demo-data/.

One incident is seeded already diagnosed (demo-data/seed-diagnoses.json) so a
first-time visitor sees a finished investigation without spending a model
run. Its tool trace comes from executing the real tools on the fixtures; only
the diagnosis text is pre-written, and the evidence is labeled as such.
"""
from __future__ import annotations

import json
import logging

from sqlalchemy.orm import Session

from .models import Incident
from .timeutil import iso_z, parse_ts
from .tools import DEMO_DATA_DIR, _load

logger = logging.getLogger(__name__)


def _precomputed_evidence(spec: dict, incident: Incident) -> tuple[dict, dict]:
    """Run the spec's tool calls for real and validate the canned diagnosis."""
    from .agent import RunState, call_tool, validate_diagnosis

    anchor = parse_ts(iso_z(incident.detected_at))
    state = RunState()
    for i, call in enumerate(spec["tool_calls"]):
        call_tool(state, lambda event: None, f"seed_{i}", call["name"], call["input"], anchor)
    diagnosis, problems = validate_diagnosis(spec["diagnosis"], state)
    if problems:
        # Fixture drift: keep the app booting, but make it loud.
        logger.warning("Seed diagnosis for %s fails grounding: %s", incident.external_id, problems)
    evidence = {
        "model": "precomputed sample",
        "precomputed": True,
        "note": spec.get("note"),
        "iterations": None,
        "usage": None,
        "duration_ms": None,
        "forced_final_turn": False,
        "fallback": False,
        "symptom_onset": state.symptom_onset,
        "tool_calls": state.tool_calls,
        "validation_rejections": [],
    }
    return diagnosis, evidence


def seed_incidents(db: Session) -> int:
    """Insert fixture incidents that aren't in the DB yet. Returns count added."""
    from .agent import store_diagnosis

    fixtures = _load("incidents.json")
    seeds_path = DEMO_DATA_DIR / "seed-diagnoses.json"
    diagnosed = json.loads(seeds_path.read_text()) if seeds_path.exists() else {}
    existing = {row.external_id for row in db.query(Incident.external_id).all()}
    added = 0
    for item in fixtures:
        if item["external_id"] in existing:
            continue
        detected_at = parse_ts(item["detected_at"]).replace(tzinfo=None)
        incident = Incident(
            external_id=item["external_id"],
            service=item["service"],
            repo=item["repo"],
            alert=item["alert"],
            severity=item["severity"],
            detected_at=detected_at,
            signals_json=json.dumps(item["signals"]),
        )
        spec = diagnosed.get(item["external_id"])
        if spec:
            store_diagnosis(db, incident, *_precomputed_evidence(spec, incident), detected_at)
        db.add(incident)
        added += 1
    db.commit()
    return added
