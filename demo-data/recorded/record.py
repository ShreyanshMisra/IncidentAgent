"""Run the sample service for real and record what happened.

    uv run record.py                 (from this folder; takes about five minutes)
    uv run record.py NAME [NAME...]  (only these runs, keeping the recorded incident)

Nothing here is simulated. The service runs on uvicorn with the real FastAPI,
httpx and SQLAlchemy, a real pricing server starts hanging on half its calls,
and real clients give up after ten seconds. The first run is the incident: its
OpenTelemetry traces and the git history are all that `app.lab.capture` gets.
The other runs leave something out, to check what the replay predicts.
"""
# /// script
# requires-python = ">=3.11,<3.14"
# dependencies = [
#   "fastapi", "httpx", "sqlalchemy>=2", "greenlet", "uvicorn", "opentelemetry-sdk",
#   "opentelemetry-instrumentation-fastapi", "opentelemetry-instrumentation-httpx",
#   "opentelemetry-instrumentation-sqlalchemy", "opentelemetry-exporter-otlp-proto-common",
# ]
# ///
from __future__ import annotations

import asyncio
import base64
import gzip
import json
import os
import random
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUIET_S, INCIDENT_S = 60, 180
RATE = 30  # requests a second, half for events and half for venues
CLIENT_TIMEOUT_S = 10.0
STALL_SHARE, STALL_S = 0.5, 30.0
PRICING_PORT = 8700


def tracing(service: str, out: str):
    """Real OpenTelemetry spans, written as OTLP/JSON lines like the Collector's file exporter."""
    from google.protobuf.json_format import MessageToDict
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

    class FileExporter(SpanExporter):
        def export(self, spans):
            message = MessageToDict(encode_spans(spans), use_integers_for_enums=True)
            for rs in message["resourceSpans"]:
                for scope in rs["scopeSpans"]:
                    for span in scope["spans"]:
                        for event in span.get("events", []):  # stack traces name local folders
                            event["attributes"] = [a for a in event["attributes"] if a["key"] != "exception.stacktrace"]
                        for key in ("traceId", "spanId", "parentSpanId"):  # OTLP/JSON wants hex
                            if key in span:
                                span[key] = base64.b64decode(span[key]).hex()
            with open(out, "a") as f:
                f.write(json.dumps(message, separators=(",", ":")) + "\n")
            return SpanExportResult.SUCCESS

    provider = TracerProvider(resource=Resource.create({"service.name": service}))
    provider.add_span_processor(BatchSpanProcessor(FileExporter(), max_queue_size=100_000))
    trace.set_tracer_provider(provider)
    return provider


def serve(tree: str, port: str, out: str) -> None:
    """The service under test, with standard auto-instrumentation and no other changes."""
    provider = tracing("ticket-sales", out)
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    HTTPXClientInstrumentor().instrument()
    SQLAlchemyInstrumentor().instrument()
    sys.path.insert(0, tree)
    import uvicorn
    from src.app import app

    FastAPIInstrumentor.instrument_app(app, exclude_spans=["send", "receive"])
    uvicorn.run(app, host="127.0.0.1", port=int(port), log_level="error", timeout_graceful_shutdown=1)
    provider.shutdown()


def pricing(stall_from: str) -> None:
    """The dependency: quick, until half its calls start to hang."""
    import uvicorn

    begins, luck = float(stall_from), random.Random(1)

    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        share = float(scope["path"].split("/")[2]) if scope["path"].startswith("/share/") else STALL_SHARE
        slow = time.time() >= begins and luck.random() < share
        await asyncio.sleep(STALL_S if slow else luck.uniform(0.03, 0.06))
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b'{"amount": 42.5}'})

    uvicorn.run(app, host="127.0.0.1", port=PRICING_PORT, log_level="error", timeout_graceful_shutdown=1)


def load(port: str, begins: str, seed: str, out: str, summary: str) -> None:
    """Callers arrive at their own pace, whether or not the service keeps up."""
    provider = tracing("edge", out)
    import httpx
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    HTTPXClientInstrumentor().instrument()
    start, luck, rows = float(begins), random.Random(int(seed)), []

    async def one(client, i: int) -> None:
        path = f"/events/{luck.randrange(1, 200)}" if luck.random() < 0.5 else f"/venues/{luck.randrange(1, 40)}"
        due = (i + luck.random()) / RATE
        await asyncio.sleep(max(0, start + due - time.time()))
        sent = time.time()
        try:
            ok = (await client.get(path)).status_code < 500
        except httpx.HTTPError:
            ok = False
        rows.append((due, ok, time.time() - sent))

    async def main() -> None:
        limits = httpx.Limits(max_connections=None, max_keepalive_connections=50)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=CLIENT_TIMEOUT_S,
                                     limits=limits) as client:
            await asyncio.gather(*(one(client, i) for i in range(RATE * (QUIET_S + INCIDENT_S))))

    asyncio.run(main())
    provider.shutdown()
    Path(summary).write_text(json.dumps(sorted(rows)))


def _wait_for(port: int, deadline: float) -> None:
    while time.time() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            time.sleep(0.2)
    raise SystemExit(f"nothing answered on port {port} in time")


def main(only: list[str]) -> None:
    from make_repo import build

    work = Path(tempfile.mkdtemp(prefix="record-"))
    repo, bundle = work / "ticket-sales", HERE / "ticket-sales.bundle"
    if only:
        subprocess.run(["git", "clone", "-q", str(bundle), str(repo)], check=True)
    else:
        build(repo, datetime.now(UTC))
        subprocess.run(["git", "bundle", "create", "-q", str(bundle), "--all"], cwd=repo, check=True)
    log = subprocess.run(["git", "log", "--format=%h %s"], cwd=repo, check=True, capture_output=True, text=True).stdout
    shas = {subject: sha for sha, subject in (line.split(" ", 1) for line in log.splitlines())}
    retries = shas["Retry pricing so a blip doesn't hide the price"]
    longer = shas["Give slow pricing calls time to answer"]

    database = work / "tickets.db"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE venues (id INTEGER PRIMARY KEY, name TEXT, city TEXT)")
        db.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, title TEXT)")
        db.executemany("INSERT INTO venues VALUES (?, ?, ?)", [(i, f"Hall {i}", "Boston") for i in range(1, 200)])
        db.executemany("INSERT INTO events VALUES (?, ?)", [(i, f"Night {i}") for i in range(1, 1000)])

    # (id, commits left out, share of pricing calls that hang, seed for the callers)
    runs = [
        ("incident", [], STALL_SHARE, 1),
        ("incident-again", [], STALL_SHARE, 2),
        ("without-retries", [retries], STALL_SHARE, 1),
        ("without-longer-timeout", [longer], STALL_SHARE, 1),
        ("without-slow-pricing", [], 0.0, 1),
        ("fewer-hang-25", [], 0.25, 1),
        ("fewer-hang-35", [], 0.35, 1),
        ("fewer-hang-40", [], 0.40, 1),
        ("fewer-hang-45", [], 0.45, 1),
        ("more-hang-70", [], 0.70, 1),
    ]
    runs = [r for r in runs if (r[0] in only if only else "hang" not in r[0])]
    begins = time.time() + 20
    me = [sys.executable, str(HERE / "record.py")]
    keep, loads = [subprocess.Popen([*me, "pricing", str(begins + QUIET_S)])], []
    try:
        for n, (name, reverted, share, _) in enumerate(runs):
            tree = work / name
            subprocess.run(["git", "clone", "-q", str(repo), str(tree)], check=True)
            for sha in reverted:
                subprocess.run(["git", "revert", "--no-commit", sha], cwd=tree, check=True)
            port = str(8701 + n)
            url = f"http://127.0.0.1:{PRICING_PORT}" + ("" if share == STALL_SHARE else f"/share/{share}")
            env = {**os.environ, "DATABASE_URL": f"sqlite:///{database}", "PRICING_URL": url}
            keep.append(subprocess.Popen([*me, "serve", str(tree), port, str(work / f"{name}.service.jsonl")], env=env))
        for n in range(len(runs)):
            _wait_for(8701 + n, begins - 3)
        for n, (name, *_, seed) in enumerate(runs):
            loads.append(subprocess.Popen([*me, "load", str(8701 + n), str(begins), str(seed),
                                           str(work / f"{name}.edge.jsonl"), str(work / f"{name}.json")]))
        for p in loads:
            p.wait(timeout=QUIET_S + INCIDENT_S + 90)
    finally:
        for p in [*loads, *reversed(keep)]:
            p.terminate()
        for p in [*loads, *keep]:
            p.wait(timeout=60)

    if not only:
        with gzip.GzipFile(HERE / "traces.jsonl.gz", "wb", mtime=0) as f:
            for part in ("edge", "service"):
                f.write((work / f"incident.{part}.jsonl").read_bytes().replace(str(work).encode(), b"/srv"))
    out = HERE / "measured.json"
    saved = json.loads(out.read_text()) if only else {
        "recorded_at": datetime.fromtimestamp(begins, UTC).isoformat(timespec="seconds"), "runs": []}
    for name, reverted, share, _ in runs:
        rows = [r for r in json.loads((work / f"{name}.json").read_text()) if r[0] >= QUIET_S]
        saved["runs"] = [r for r in saved["runs"] if r["id"] != name] + [{
            "id": name, "left_out": reverted, "hang_share": share, "requests": len(rows),
            "error_pct": round(100 * sum(not ok for _, ok, _ in rows) / len(rows), 2)}]
    out.write_text(json.dumps(saved, indent=2) + "\n")
    print(json.dumps(saved["runs"], indent=1), "\nraw files:", work)


if __name__ == "__main__":
    part = {"serve": serve, "pricing": pricing, "load": load}.get(sys.argv[1] if sys.argv[1:] else "")
    part(*sys.argv[2:]) if part else main(sys.argv[1:])
