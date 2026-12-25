"""Incident Agent — FastAPI application entrypoint."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .config import settings
from .db import SessionLocal, get_db, init_db
from .lab import experiment, gate, outages, patching
from .models import Guard, Incident
from .ratelimit import check_mutation_allowed, check_run_allowed
from .seed import seed_incidents
from .streams import (
    StreamRun,
    any_run_active,
    get_or_start_postmortem_run,
    get_or_start_rerun,
    get_or_start_run,
    is_analysis_running,
    is_postmortem_running,
    is_rerun_running,
)
from .timeutil import iso_z, parse_ts
from .tools import _load, fixture_repos, known_services

logging.basicConfig(level=logging.INFO)

SESSION_COOKIE = "ia_session"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Create the SQLite schema and load the sample incidents on startup.
    init_db()
    with SessionLocal() as db:
        seed_incidents(db)
    yield


# The interactive docs and schema are handy locally but just advertise the
# attack surface on the public demo.
_docs = {} if not settings.is_production else {
    "docs_url": None,
    "redoc_url": None,
    "openapi_url": None,
}
app = FastAPI(title=settings.app_name, version="0.3.0", lifespan=lifespan, **_docs)

# The Vite dev server runs on :5173 during local development. Credentials are
# allowed so the session cookie works across the two local ports.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --- demo passcode → session cookie ---------------------------------------

def _session_signature(expires: int) -> str:
    return hmac.new(
        settings.demo_passcode.encode(), f"ia-session:{expires}".encode(), hashlib.sha256
    ).hexdigest()


def _issue_session_token() -> tuple[str, int]:
    max_age = settings.demo_session_hours * 3600
    expires = int(time.time()) + max_age
    return f"{expires}.{_session_signature(expires)}", max_age


def _valid_session(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    expires_str, _, signature = token.partition(".")
    try:
        expires = int(expires_str)
    except ValueError:
        return False
    if expires < time.time():
        return False
    return hmac.compare_digest(signature, _session_signature(expires))


def _passcode_ok(provided: str | None) -> bool:
    return bool(provided) and hmac.compare_digest(provided, settings.demo_passcode)


def has_access(
    x_demo_passcode: str | None = Header(default=None),
    ia_session: str | None = Cookie(default=None),
) -> bool:
    """Whether this visitor may spend model budget and change shared data."""
    return not settings.demo_passcode or _passcode_ok(x_demo_passcode) or _valid_session(ia_session)


def require_passcode(allowed: bool = Depends(has_access)) -> None:
    """Gate the destructive and free-text endpoints behind the demo passcode.

    Accepts the passcode in the X-Demo-Passcode header, or the HttpOnly session
    cookie issued by POST /api/demo/auth (which is what the browser uses —
    EventSource sends cookies, so the passcode never has to ride in a URL).
    Disabled when DEMO_PASSCODE is empty (local development).
    """
    if not allowed:
        raise HTTPException(status_code=401, detail="Invalid or missing demo passcode")


def _model_enabled() -> bool:
    return settings.analysis_engine != "replay" and bool(settings.anthropic_api_key)


def _choose_engine(request: Request, allowed: bool) -> str:
    """Use the model when this visitor may spend and budget remains.

    Otherwise the run still happens, without a model. With ANALYSIS_ENGINE=claude
    there is no falling back, and running out of budget is an error (429).
    """
    if _model_enabled() and allowed:
        try:
            check_run_allowed(request)
            return "claude"
        except HTTPException:
            if settings.analysis_engine == "claude":
                raise
    check_mutation_allowed(request)
    return "replay"


# All API endpoints live under /api so their paths never collide with the SPA's
# client-side routes (e.g. GET /api/incidents/{id} vs the browser route
# /incidents/{id}). The static/SPA handlers below stay on the app at root.
api = APIRouter()


@api.get("/health")
def health() -> dict:
    """Liveness probe used by Render, the frontend, and smoke tests."""
    return {
        "status": "ok",
        "app": settings.app_name,
        "environment": settings.environment,
        "model": settings.anthropic_model,
        "anthropic_configured": bool(settings.anthropic_api_key),
        "engine": "claude" if _model_enabled() else "replay",
        "custom_code_allowed": settings.custom_code_allowed,
        "passcode_required": bool(settings.demo_passcode),
        "limits": {
            "runs_per_ip_per_hour": settings.runs_per_ip_per_hour,
            "runs_per_day": settings.runs_per_day,
        },
    }


@api.post("/demo/auth")
def demo_auth(
    response: Response,
    x_demo_passcode: str | None = Header(default=None),
    ia_session: str | None = Cookie(default=None),
) -> dict:
    """Exchange the passcode for a short-lived HttpOnly session cookie.

    Called with the X-Demo-Passcode header from the passcode form, or with no
    header to check whether the browser already holds a valid session.
    """
    if not settings.demo_passcode:
        return {"ok": True}
    if _passcode_ok(x_demo_passcode):
        token, max_age = _issue_session_token()
        response.set_cookie(
            SESSION_COOKIE,
            token,
            max_age=max_age,
            httponly=True,
            secure=settings.is_production,
            samesite="lax",
            path="/api",
        )
        return {"ok": True}
    if _valid_session(ia_session):
        return {"ok": True}
    raise HTTPException(status_code=401, detail="Invalid or missing demo passcode")


class IncidentCreate(BaseModel):
    """Create an incident from a demo template or from custom fields."""

    template: str | None = Field(
        default=None, description="external_id of a demo-data template incident"
    )
    service: str | None = Field(default=None, max_length=128)
    repo: str | None = Field(default=None, max_length=256)
    alert: str | None = Field(default=None, max_length=2000)
    severity: str = Field(default="SEV2", pattern=r"^SEV[1-4]$")
    signals: list[str] = Field(default_factory=list, max_length=20)


def _load_templates() -> list[dict]:
    return _load("incidents.json")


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


@api.get("/services")
def list_services() -> dict:
    """What the simulated environment knows about, for the custom-incident form.

    Services with metrics/traffic fixtures give the agent full evidence; repos
    listed here are served from fixtures, and any other owner/repo is read
    live from the GitHub API.
    """
    return {"services": known_services(), "fixture_repos": fixture_repos()}


@api.post(
    "/incidents",
    status_code=201,
    dependencies=[Depends(check_mutation_allowed)],
)
def create_incident(
    body: IncidentCreate, db: Session = Depends(get_db), allowed: bool = Depends(has_access)
) -> dict:
    """Fire a new simulated incident (from a template, or custom fields).

    Anyone may fire a template. Custom text is shown to every visitor, so it
    needs the passcode.
    """
    if not body.template:
        require_passcode(allowed)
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
            detected_at=parse_ts(template["detected_at"]).replace(tzinfo=None),
            signals_json=json.dumps(template["signals"]),
        )
    else:
        if not (body.service and body.repo and body.alert):
            raise HTTPException(
                status_code=422,
                detail="Provide either 'template' or service+repo+alert",
            )
        base = f"INC-{datetime.now(UTC):%Y-%m%d}"
        incident = Incident(
            external_id=_unique_external_id(db, base),
            service=body.service,
            repo=body.repo,
            alert=body.alert,
            severity=body.severity,
            detected_at=datetime.now(UTC).replace(tzinfo=None),
            signals_json=json.dumps(body.signals),
        )
    db.add(incident)
    db.commit()
    db.refresh(incident)
    return incident.to_dict()


@api.post(
    "/demo/reset",
    dependencies=[Depends(require_passcode), Depends(check_mutation_allowed)],
)
def reset_demo(db: Session = Depends(get_db)) -> dict:
    """Wipe all incidents and re-seed the pristine fixtures.

    Refused with 409 while an agent run is in flight: its worker would
    otherwise write a diagnosis for a row that no longer exists.
    """
    if any_run_active():
        raise HTTPException(
            status_code=409,
            detail="An agent run is in progress; reset once it finishes.",
        )
    deleted = db.query(Incident).delete()
    db.query(Guard).delete()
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


def _get_incident_or_404(db: Session, incident_id: int) -> Incident:
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return incident


@api.get("/incidents/{incident_id}")
def get_incident(incident_id: int, db: Session = Depends(get_db)) -> dict:
    incident = _get_incident_or_404(db, incident_id)
    return _with_run_flags(incident.to_dict(), incident.id)


@api.get("/incidents/{incident_id}/evidence")
def get_evidence(incident_id: int, db: Session = Depends(get_db)) -> dict:
    """The persisted tool trace behind the diagnosis (raw tool outputs etc.)."""
    incident = _get_incident_or_404(db, incident_id)
    if incident.evidence is None:
        raise HTTPException(status_code=404, detail="No evidence yet; analyze the incident first")
    return incident.evidence


@api.get("/incidents/{incident_id}/experiment")
def get_experiment(incident_id: int, db: Session = Depends(get_db)) -> dict:
    """The incident replayed with every combination of suspects. No model call."""
    incident = _get_incident_or_404(db, incident_id)
    if not experiment.has_replica(incident.service, incident.repo):
        raise HTTPException(status_code=404, detail="There is no replica of this service to replay")
    return experiment.present(experiment.get(incident.service), incident.detected_at)


def _last_event_id(request: Request) -> int | None:
    raw = request.headers.get("last-event-id")
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


def _sse_response(run: StreamRun | None, after: int) -> StreamingResponse:
    """Stream a run's events as SSE with ids, so reconnects can resume.

    `run=None` means "a reconnect for a run that already finished": tell the
    client it's done (it reloads the incident) instead of starting a new run.
    """

    def event_source():
        if run is None:
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
            return
        for item in run.subscribe(after=after):
            if item is None:
                yield ": ping\n\n"  # heartbeat comment
            else:
                event_id, event = item
                yield f"id: {event_id}\ndata: {json.dumps(event)}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@api.get("/incidents/{incident_id}/analyze/stream")
def analyze_stream(
    incident_id: int, request: Request, db: Session = Depends(get_db), allowed: bool = Depends(has_access)
):
    """SSE stream of the agent's real tool-call events while it analyzes.

    Idempotent: if an analysis is already running for this incident, the
    connection attaches to it instead of starting a second Claude loop. A
    reconnect carrying Last-Event-ID resumes after that event. Starting a new
    run is rate-limited (per client and globally); attaching is free. Without a
    key, a passcode, or budget, the run uses no model.
    """
    _get_incident_or_404(db, incident_id)
    last_id = _last_event_id(request)
    if last_id is not None and not is_analysis_running(incident_id):
        return _sse_response(None, -1)
    run = get_or_start_run(incident_id, before_start=lambda: _choose_engine(request, allowed))
    return _sse_response(run, last_id if last_id is not None else -1)


@api.get("/incidents/{incident_id}/resolve/stream")
def resolve_stream(
    incident_id: int, request: Request, db: Session = Depends(get_db), allowed: bool = Depends(has_access)
):
    """SSE stream of the postmortem draft as the agent writes it.

    Idempotent like the analyze stream. The incident is marked resolved when
    the draft completes.
    """
    incident = _get_incident_or_404(db, incident_id)
    if incident.diagnosis is None:
        raise HTTPException(
            status_code=409, detail="Incident has no diagnosis yet; analyze it first"
        )
    last_id = _last_event_id(request)
    if last_id is not None and not is_postmortem_running(incident_id):
        return _sse_response(None, -1)
    run = get_or_start_postmortem_run(
        incident_id, before_start=lambda: _choose_engine(request, allowed)
    )
    return _sse_response(run, last_id if last_id is not None else -1)


@api.get("/incidents/{incident_id}/experiment/rerun")
def rerun_experiment(incident_id: int, request: Request, db: Session = Depends(get_db)):
    """SSE stream: run every replay again, live, and compare the receipts."""
    incident = _get_incident_or_404(db, incident_id)
    if not experiment.has_replica(incident.service, incident.repo):
        raise HTTPException(status_code=404, detail="There is no replica of this service to replay")
    last_id = _last_event_id(request)
    if last_id is not None and not is_rerun_running(incident_id):
        return _sse_response(None, -1)

    def allow() -> str:
        check_mutation_allowed(request)
        return "replay"

    run = get_or_start_rerun(incident_id, before_start=allow)
    return _sse_response(run, last_id if last_id is not None else -1)


# --- guards: solved incidents that later changes must survive -----------------

class ChangeCheck(BaseModel):
    """A proposed change: one of the samples, a diff, or whole edited files."""

    change: str | None = Field(default=None, max_length=64)
    service: str | None = Field(default=None, max_length=128)
    diff: str | None = Field(default=None, max_length=50_000)
    files: dict[str, str] | None = Field(default=None, max_length=20)


@api.get("/guards")
def list_guards(db: Session = Depends(get_db)) -> list[dict]:
    """Every guard, with the incident it came from."""
    ids = {i.external_id: i.id for i in db.query(Incident.external_id, Incident.id)}
    return [
        {**gate.describe(g.service), "incident": g.incident_external_id,
         "incident_id": ids.get(g.incident_external_id), "created_at": iso_z(g.created_at),
         "checked": g.checked, "blocked": g.blocked}
        for g in db.query(Guard).order_by(Guard.created_at)
    ]


@api.get("/outages")
def list_outages() -> list[dict]:
    """Well-known outages rebuilt from their public reports."""
    return outages.summaries()


@api.get("/outages/{outage_id}")
def get_outage(outage_id: str) -> dict:
    if outage_id not in outages.case_ids():
        raise HTTPException(status_code=404, detail="No such outage")
    return outages.present(outage_id)


@api.get("/changes")
def list_changes() -> list[dict]:
    """Sample changes to run through the gate."""
    return list(gate.sample_changes())


@api.get("/replicas/{service}/files")
def replica_files(service: str) -> dict:
    """The current source of a guarded service, for writing a change against."""
    if not experiment.has_replica(service):
        raise HTTPException(status_code=404, detail="No replica of that service")
    tree = gate.main_tree(service)
    return {"service": service, "files": {p: t for p, t in sorted(tree.items()) if p.endswith(".py") and t}}


@api.post("/gate", dependencies=[Depends(check_mutation_allowed)])
def check_change(body: ChangeCheck, db: Session = Depends(get_db)) -> dict:
    """Replay a solved incident with a proposed change applied."""
    if body.change:
        sample = next((c for c in gate.sample_changes() if c["id"] == body.change), None)
        if sample is None:
            raise HTTPException(status_code=404, detail="Unknown change")
        service, diff = sample["service"], sample["diff"]
    else:
        if not settings.custom_code_allowed:
            raise HTTPException(status_code=403, detail="This server only runs the sample changes")
        if not (body.service and (body.diff or body.files)):
            raise HTTPException(status_code=422, detail="Send 'change', or 'service' and 'diff' or 'files'")
        service, diff = body.service, body.diff
        if not experiment.has_replica(service):
            raise HTTPException(status_code=404, detail="No replica of that service")
    guard = db.query(Guard).filter_by(service=service).first()
    if guard is None:
        raise HTTPException(
            status_code=409,
            detail=f"{service} has no guard yet. Investigate its incident first.",
        )
    try:
        if diff is None:
            main = gate.main_tree(service)
            diff = patching.diff_trees(main, {**main, **body.files})
            if not diff:
                raise HTTPException(status_code=422, detail="That change is the same as the current code")
        result = gate.check(service, diff, trusted=bool(body.change))
    except patching.PatchError as exc:
        raise HTTPException(status_code=422, detail=f"That change doesn't apply: {exc}") from exc
    guard.checked += 1
    guard.blocked += result["verdict"] == "blocked"
    db.commit()
    return {**result, "incident": guard.incident_external_id, "diff": diff}


@api.get("/incidents/{incident_id}/postmortem", response_class=PlainTextResponse)
def get_postmortem(incident_id: int, db: Session = Depends(get_db)) -> str:
    """Return the raw postmortem markdown."""
    incident = _get_incident_or_404(db, incident_id)
    if incident.postmortem_markdown is None:
        raise HTTPException(
            status_code=404,
            detail="No postmortem yet; resolve the incident first",
        )
    return incident.postmortem_markdown


# --- webhooks ---------------------------------------------------------------

def _require_webhook_secret(secret: str, name: str) -> None:
    """In production an unsigned webhook would let anyone create incidents."""
    if settings.is_production and not secret:
        raise HTTPException(
            status_code=503,
            detail=f"{name} is not configured; this webhook is disabled.",
        )


@api.post("/webhooks/sentry", status_code=201)
async def sentry_webhook(request: Request, db: Session = Depends(get_db)) -> dict:
    """Turn a Sentry issue-alert webhook into an incident.

    Parses both the legacy service-hook shape and the newer
    {"action": ..., "data": {"event"|"issue": ...}} integration shape,
    defensively — Sentry payloads vary by integration type.

    When SENTRY_CLIENT_SECRET is configured, the request must carry a valid
    HMAC-SHA256 signature (sentry-hook-signature) over the raw body. In
    production the secret is mandatory.
    """
    _require_webhook_secret(settings.sentry_client_secret, "SENTRY_CLIENT_SECRET")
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

    title = event.get("title") or issue.get("title") or payload.get("message") or "Sentry error"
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

    now = datetime.now(UTC)
    incident = Incident(
        external_id=_unique_external_id(db, f"SENTRY-{now:%Y%m%d-%H%M%S}"),
        service=settings.sentry_service or project or "unknown-service",
        repo=settings.sentry_repo,
        alert=str(title)[:2000],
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
    required; in production the secret is mandatory.
    """
    _require_webhook_secret(settings.github_webhook_secret, "GITHUB_WEBHOOK_SECRET")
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

    now = datetime.now(UTC)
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


app.include_router(api, prefix="/api")


# --- Static frontend (production single-container deploy) -------------------
# When the built frontend is present (the Docker build copies it in), serve it
# from the same origin as the API — one URL, no CORS. In local dev the folder
# is absent and the Vite dev server serves the UI instead.
_STATIC_DIR = Path(
    os.environ.get("FRONTEND_DIST_DIR")
    or (Path(__file__).resolve().parents[1] / "static")
).resolve()


def _static_file(full_path: str) -> Path | None:
    """Resolve a request path to a file inside _STATIC_DIR, or None.

    Resolving first and then checking containment blocks `..` segments,
    encoded traversal, and symlinks that point outside the build directory.
    """
    if not full_path:
        return None
    candidate = (_STATIC_DIR / full_path).resolve()
    if not candidate.is_relative_to(_STATIC_DIR) or not candidate.is_file():
        return None
    return candidate


if _STATIC_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=_STATIC_DIR / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        """Serve built assets by path, and index.html for SPA client routes.

        Registered last, so it only catches paths no API route claimed.
        """
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        return FileResponse(_static_file(full_path) or (_STATIC_DIR / "index.html"))

else:

    @app.get("/", include_in_schema=False)
    def root() -> dict:
        return {"message": f"{settings.app_name} backend. See /api/health."}
