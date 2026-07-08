"""Seed the database with the sample incidents from demo-data/."""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy.orm import Session

from .models import Incident
from .tools import DEMO_DATA_DIR


def seed_incidents(db: Session) -> int:
    """Insert fixture incidents that aren't in the DB yet. Returns count added."""
    fixtures = json.loads((DEMO_DATA_DIR / "incidents.json").read_text())
    existing = {row.external_id for row in db.query(Incident.external_id).all()}
    added = 0
    for item in fixtures:
        if item["external_id"] in existing:
            continue
        db.add(
            Incident(
                external_id=item["external_id"],
                service=item["service"],
                repo=item["repo"],
                alert=item["alert"],
                severity=item["severity"],
                detected_at=datetime.fromisoformat(
                    item["detected_at"].replace("Z", "+00:00")
                ).replace(tzinfo=None),
                signals_json=json.dumps(item["signals"]),
            )
        )
        added += 1
    db.commit()
    return added
