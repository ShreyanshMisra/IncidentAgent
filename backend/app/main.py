"""Incident Agent — FastAPI application entrypoint."""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .agent import analyze_incident, generate_postmortem
from .config import settings
from .db import SessionLocal, get_db, init_db
from .models import Incident
from .seed import seed_incidents
from .streams import (
    get_or_start_postmortem_run,
    get_or_start_run,
    is_analysis_running,
    is_postmortem_running,
)
from .tools import DEMO_DATA_DIR

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create the SQLite schema and load the sample incidents on startup.
    init_db()
    with SessionLocal() as db:
        seed_incidents(db)
    yield


app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)

# The Vite dev server runs on :5173 during local development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)


def require_passcode(
    x_demo_passcode: str | None = Header(default=None),
    passcode: str | None = Query(default=None),
) -> None:
    """Gate the money-spending / mutating endpoints behind a shared passcode.

    Accepts the passcode via the X-Demo-Passcode header (fetch calls) or a
    ?passcode= query param (EventSource can't set headers). When
    settings.demo_passcode is empty the gate is disabled — the right default
    for local development.
    """
    expected = settings.demo_passcode
    if not expected:
        return
    provided = x_demo_passcode or passcode
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing demo passcode")


# All API endpoints live under /api so their paths never collide with the SPA's
# client-side routes (e.g. GET /api/incidents/{id} vs the browser route
# /incidents/{id}). The static/SPA handlers below stay on the app at root.
api = APIRouter()


@api.get("/health")
def health() -> dict:
    """Liveness probe used by the frontend and for smoke tests."""
    return {
        "status": "ok",
        "app": settings.app_name,
        "environment": settings.environment,
        "model": settings.anthropic_model,
        "anthropic_configured": bool(settings.anthropic_api_key),
        "passcode_required": bool(settings.demo_passcode),
    }


@api.post("/demo/auth", dependencies=[Depends(require_passcode)])
def demo_auth() -> dict:
    """Validate a passcode (used by the frontend gate). 401 if it doesn't match."""
    return {"ok": True}


class IncidentCreate(BaseModel):
    """Create an incident from a demo template or from custom fields."""

    template: str | None = Field(
        default=None, description="external_id of a demo-data template incident"
    )
    service: str | None = None
    repo: str | None = None
    alert: str | None = None
    severity: str = "SEV2"
    signals: list[str] = []


def _load_templates() -> list[dict]:
    return json.loads((DEMO_DATA_DIR / "incidents.json").read_text())


def _unique_external_id(db: Session, base: str) -> str:
    """INC-2026-0714, INC-2026-0714-2, INC-2026-0714-3, ..."""
    if db.query(Incident).filter_by(external_id=base).first() is None:
        return base
    n = 2
    while db.query(Incident).filter_by(external_id=f"{base}-{n}").first() is not None:
        n += 1
    return f"{base}-{n}"


@api.get("/templates")
def list_templates() -> list[dict]:
    """The pre-built demo incidents that can be triggered from the UI."""
    return _load_templates()


@api.post("/incidents", status_code=201, dependencies=[Depends(require_passcode)])
def create_incident(body: IncidentCreate, db: Session = Depends(get_db)) -> dict:
    """Fire a new simulated incident (from a template, or custom fields)."""
    if body.template:
        template = next(
            (t for t in _load_templates() if t["external_id"] == body.template), None
        )
        if template is None:
            raise HTTPException(status_code=404, detail="Unknown template")
        incident = Incident(
            external_id=_unique_external_id(db, template["external_id"]),
            service=template["service"],
            repo=template["repo"],
            alert=template["alert"],
            severity=template["severity"],
            # Keep the fixture detection time: the demo commits/metrics are
            # anchored to it, so the agent's time correlation stays realistic.
            detected_at=datetime.fromisoformat(
                template["detected_at"].replace("Z", "+00:00")
            ).replace(tzinfo=None),
            signals_json=json.dumps(template["signals"]),
        )
    else:
        if not (body.service and body.repo and body.alert):
            raise HTTPException(
                status_code=422,
                detail="Provide either 'template' or service+repo+alert",
            )
        base = f"INC-{datetime.now(timezone.utc):%Y-%m%d}"
        incident = Incident(
            external_id=_unique_external_id(db, base),
            service=body.service,
            repo=body.repo,
            alert=body.alert,
            severity=body.severity,
            detected_at=datetime.now(timezone.utc).replace(tzinfo=None),
            signals_json=json.dumps(body.signals),
        )
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return incident.to_dict()


@api.post("/demo/reset", dependencies=[Depends(require_passcode)])
def reset_demo(db: Session = Depends(get_db)) -> dict:
    """Wipe all incidents and re-seed the pristine fixtures.

    Handy for repeat demos: clears triggered/diagnosed/resolved incidents (and
    the duplicate INC-…-2, -3 rows that accumulate) back to the two seed rows.
    """
    deleted = db.query(Incident).delete()
    db.commit()
    added = seed_incidents(db)
    return {"deleted": deleted, "seeded": added}


def _with_run_flags(payload: dict, incident_id: int) -> dict:
    """Annotate an incident dict with live-run flags from the SSE registry.

    These come from the in-memory run registry, not the DB — a run in flight
    isn't reflected in incident.status (which only flips to 'diagnosed' when the
    agent finishes). They let the UI reattach to a live stream after the user
    navigates away and back.
    """
    payload["analysis_running"] = is_analysis_running(incident_id)
    payload["postmortem_running"] = is_postmortem_running(incident_id)
    return payload


@api.get("/incidents")
def list_incidents(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.query(Incident).order_by(Incident.detected_at.desc()).all()
    return [_with_run_flags(row.to_dict(), row.id) for row in rows]


@api.get("/incidents/{incident_id}")
def get_incident(incident_id: int, db: Session = Depends(get_db)) -> dict:
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return _with_run_flags(incident.to_dict(), incident.id)


@api.post("/incidents/{incident_id}/analyze", dependencies=[Depends(require_passcode)])
async def analyze(incident_id: int, db: Session = Depends(get_db)) -> dict:
    """Run the agent's tool-use loop and return the structured diagnosis."""
    if not settings.anthropic_api_key:
        raise HTTPException(
            status_code=503,
            detail="ANTHROPIC_API_KEY is not configured (set it in .env)",
        )
    try:
        # The Anthropic call is blocking; keep the event loop free.
        diagnosis = await run_in_threadpool(analyze_incident, incident_id, db)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"incident_id": incident_id, "status": "diagnosed", "diagnosis": diagnosis}


@api.get(
    "/incidents/{incident_id}/analyze/stream",
    dependencies=[Depends(require_passcode)],
)
def analyze_stream(incident_id: int, db: Session = Depends(get_db)):
    """SSE stream of the agent's real tool-call events while it analyzes.

    Idempotent: if an analysis is already running for this incident, the
    connection attaches to it (replaying earlier events) instead of starting
    a second Claude loop.
    """
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    if not settings.anthropic_api_key:
        raise HTTPException(
            status_code=503,
            detail="ANTHROPIC_API_KEY is not configured (set it in .env)",
        )

    run = get_or_start_run(incident_id)

    def event_source():
        for event in run.subscribe():
            if event is None:
                yield ": ping\n\n"  # heartbeat comment
            else:
                yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@api.post("/webhooks/sentry", status_code=201)
async def sentry_webhook(request: Request, db: Session = Depends(get_db)) -> dict:
    """Turn a Sentry issue-alert webhook into an incident.

    Parses both the legacy service-hook shape and the newer
    {"action": ..., "data": {"event"|"issue": ...}} integration shape,
    defensively — Sentry payloads vary by integration type.

    When SENTRY_CLIENT_SECRET is configured, the request must carry a valid
    HMAC-SHA256 signature (sentry-hook-signature) over the raw body.
    """
    raw = await request.body()
    if settings.sentry_client_secret:
        signature = request.headers.get("sentry-hook-signature", "")
        expected = hmac.new(
            settings.sentry_client_secret.encode(), raw, hashlib.sha256
        ).hexdigest()
        if not (signature and hmac.compare_digest(signature, expected)):
            raise HTTPException(status_code=401, detail="Invalid Sentry signature")

    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object")

    data = payload.get("data") or {}
    event = payload.get("event") or data.get("event") or {}
    issue = data.get("issue") or {}

    title = (
        event.get("title")
        or issue.get("title")
        or payload.get("message")
        or "Sentry error"
    )
    culprit = event.get("culprit") or issue.get("culprit") or payload.get("culprit")
    url = payload.get("url") or event.get("web_url") or issue.get("web_url")
    issue_project = issue.get("project")
    project = (
        payload.get("project_name")
        or payload.get("project")
        or (issue_project.get("slug") if isinstance(issue_project, dict) else None)
    )
    if not isinstance(project, str):
        project = None

    signals: list[str] = []
    if culprit:
        signals.append(f"culprit: {culprit}")
    # Pull the innermost stack frames from the exception, if present.
    try:
        values = event["exception"]["values"]
        frames = values[0]["stacktrace"]["frames"]
        for frame in frames[-3:]:
            signals.append(
                f"at {frame.get('filename', '?')}:{frame.get('lineno', '?')} "
                f"in {frame.get('function', '?')}"
            )
    except (KeyError, IndexError, TypeError):
        pass
    if url:
        signals.append(f"sentry: {url}")

    now = datetime.now(timezone.utc)
    incident = Incident(
        external_id=_unique_external_id(db, f"SENTRY-{now:%Y%m%d-%H%M%S}"),
        service=settings.sentry_service or project or "unknown-service",
        repo=settings.sentry_repo,
        alert=title,
        severity="SEV2",
        detected_at=now.replace(tzinfo=None),
        signals_json=json.dumps(signals),
    )
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return incident.to_dict()


@api.post("/webhooks/github")
async def github_webhook(request: Request, db: Session = Depends(get_db)):
    """Turn a GitHub push (to the default branch) into a live incident.

    This is the "my deploy broke prod" trigger: a real `git push` fires this
    webhook, we open an incident attributed to the pushed repo, and the agent's
    get_recent_commits then reads that repo live from the GitHub API and names
    the offending commit. We deliberately do NOT put the commit hash/message in
    the incident signals — the agent has to find it.

    GitHub sends a `ping` event when the webhook is added; other event types are
    ignored. When GITHUB_WEBHOOK_SECRET is set, the X-Hub-Signature-256 HMAC is
    required.
    """
    raw = await request.body()
    if settings.github_webhook_secret:
        signature = request.headers.get("x-hub-signature-256", "")
        expected = "sha256=" + hmac.new(
            settings.github_webhook_secret.encode(), raw, hashlib.sha256
        ).hexdigest()
        if not (signature and hmac.compare_digest(signature, expected)):
            raise HTTPException(status_code=401, detail="Invalid GitHub signature")

    event = request.headers.get("x-github-event", "")
    if event == "ping":
        return JSONResponse({"ok": True, "pong": True})
    if event != "push":
        return JSONResponse({"ignored": event or "unknown-event"})

    try:
        payload = json.loads(raw or b"{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON body") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object")

    repository = payload.get("repository") or {}
    full_name = repository.get("full_name") or "unknown/repo"
    default_branch = repository.get("default_branch") or "main"
    ref = payload.get("ref") or ""

    # Only default-branch pushes look like production deploys.
    if payload.get("deleted"):
        return JSONResponse({"ignored": "branch deletion"})
    if ref != f"refs/heads/{default_branch}":
        return JSONResponse({"ignored": f"push to {ref} (not the default branch)"})

    now = datetime.now(timezone.utc)
    signals = [
        "error_rate_pct climbing above baseline on the checkout path",
        "p95 latency elevated for /checkout",
        f"deploy-tripwire: armed by a push to {full_name} ({ref})",
    ]
    incident = Incident(
        external_id=_unique_external_id(db, f"GH-{now:%Y%m%d-%H%M%S}"),
        service=settings.github_service,
        repo=full_name,
        alert=(
            "HTTP 5xx error rate above threshold on "
            f"{settings.github_service} (post-deploy tripwire)"
        ),
        severity="SEV2",
        detected_at=now.replace(tzinfo=None),
        signals_json=json.dumps(signals),
    )
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return JSONResponse(incident.to_dict(), status_code=201)


@api.post("/incidents/{incident_id}/resolve", dependencies=[Depends(require_passcode)])
async def resolve(incident_id: int, db: Session = Depends(get_db)) -> dict:
    """Auto-draft the postmortem, then mark the incident resolved.

    The incident is only marked resolved once the draft succeeds — a failed
    draft leaves it 'diagnosed' so the action can be retried cleanly.
    """
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    if incident.diagnosis is None:
        raise HTTPException(
            status_code=409,
            detail="Incident has no diagnosis yet; POST /analyze first",
        )
    if not settings.anthropic_api_key:
        raise HTTPException(
            status_code=503,
            detail="ANTHROPIC_API_KEY is not configured (set it in .env)",
        )

    try:
        # The Anthropic call is blocking; keep the event loop free.
        await run_in_threadpool(generate_postmortem, incident_id, db)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    db.refresh(incident)
    return incident.to_dict()


@api.get(
    "/incidents/{incident_id}/resolve/stream",
    dependencies=[Depends(require_passcode)],
)
def resolve_stream(incident_id: int, db: Session = Depends(get_db)):
    """SSE stream of the postmortem draft as the agent writes it.

    Idempotent like the analyze stream: a duplicate connection attaches to the
    in-flight run and replays its events rather than starting a second draft.
    The incident is marked resolved when the draft completes.
    """
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    if incident.diagnosis is None:
        raise HTTPException(
            status_code=409,
            detail="Incident has no diagnosis yet; analyze it first",
        )
    if not settings.anthropic_api_key:
        raise HTTPException(
            status_code=503,
            detail="ANTHROPIC_API_KEY is not configured (set it in .env)",
        )

    run = get_or_start_postmortem_run(incident_id)

    def event_source():
        for event in run.subscribe():
            if event is None:
                yield ": ping\n\n"  # heartbeat comment
            else:
                yield f"data: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@api.get("/incidents/{incident_id}/postmortem", response_class=PlainTextResponse)
def get_postmortem(incident_id: int, db: Session = Depends(get_db)) -> str:
    """Return the raw postmortem markdown."""
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    if incident.postmortem_markdown is None:
        raise HTTPException(
            status_code=404,
            detail="No postmortem yet; resolve the incident first",
        )
    return incident.postmortem_markdown


app.include_router(api, prefix="/api")


# --- Static frontend (production single-container deploy) -------------------
# When the built frontend is present (the Docker build copies it in), serve it
# from the same origin as the API — one URL, no CORS. In local dev the folder
# is absent and the Vite dev server serves the UI instead, so the API keeps a
# small JSON root for its own health/docs discovery.
_STATIC_DIR = Path(
    os.environ.get("FRONTEND_DIST_DIR")
    or (Path(__file__).resolve().parents[1] / "static")
)

if _STATIC_DIR.is_dir():
    app.mount(
        "/assets", StaticFiles(directory=_STATIC_DIR / "assets"), name="assets"
    )

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        """Serve built assets by path, and index.html for SPA client routes.

        Registered last, so it only catches paths no API route claimed.
        """
        candidate = _STATIC_DIR / full_path
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(_STATIC_DIR / "index.html")

else:

    @app.get("/", include_in_schema=False)
    def root() -> dict:
        return {"message": f"{settings.app_name} backend. See /api/health and /docs."}
