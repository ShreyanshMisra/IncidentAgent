"""ORM models."""
from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .timeutil import iso_z


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    external_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    service: Mapped[str] = mapped_column(String(128))
    repo: Mapped[str] = mapped_column(String(256))
    alert: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(16))
    detected_at: Mapped[datetime] = mapped_column(DateTime)
    # JSON-encoded list of observed signals (kept as text for SQLite simplicity).
    signals_json: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(32), default="open")
    # JSON-encoded diagnosis produced by the agent (null until analyzed).
    diagnosis_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    # JSON-encoded evidence for the diagnosis: the ordered tool trace (inputs
    # and raw outputs), validation rejections, model, token usage, duration.
    evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    diagnosed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Slack-style advisory post generated from the diagnosis.
    advisory_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Auto-drafted postmortem, generated when the incident is resolved.
    postmortem_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def signals(self) -> list[str]:
        return json.loads(self.signals_json or "[]")

    @property
    def diagnosis(self) -> dict | None:
        return json.loads(self.diagnosis_json) if self.diagnosis_json else None

    @property
    def evidence(self) -> dict | None:
        return json.loads(self.evidence_json) if self.evidence_json else None

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "external_id": self.external_id,
            "service": self.service,
            "repo": self.repo,
            "alert": self.alert,
            "severity": self.severity,
            "detected_at": iso_z(self.detected_at),
            "signals": self.signals,
            "status": self.status,
            "diagnosis": self.diagnosis,
            "diagnosed_at": iso_z(self.diagnosed_at),
            "has_evidence": self.evidence_json is not None,
            "advisory_text": self.advisory_text,
            "has_postmortem": self.postmortem_markdown is not None,
            "resolved_at": iso_z(self.resolved_at),
        }


class Guard(Base):
    """A solved incident, kept as a check that later changes must pass."""

    __tablename__ = "guards"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # A replica holds one failure per service, so one guard covers it.
    service: Mapped[str] = mapped_column(String(128), unique=True)
    incident_external_id: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    checked: Mapped[int] = mapped_column(default=0)
    blocked: Mapped[int] = mapped_column(default=0)
