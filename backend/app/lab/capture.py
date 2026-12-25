"""Build a replica from a service's git history and its OpenTelemetry traces.

    uv run python -m app.lab.capture --repo ../shop --base v1.4 --traces traces.jsonl.gz --service shop

Nobody writes a model of the service. The code comes from git, the traffic and
the behaviour of every dependency come from the traces, and the suspects are the
commits since --base. The replica then has to reproduce the recorded incident
before it may say anything: if the full replay doesn't match, there is no verdict.

What it can run today is narrow: Python services on FastAPI with non-async
handlers, calling out through httpx and SQLAlchemy Core. Anything else is
refused with a list of what is missing, not guessed at.
"""

from __future__ import annotations

import argparse
import ast
import gzip
import json
import shutil
import statistics
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path

from .. import tools
from ..timeutil import iso_z
from . import experiment, patching
from .runtime.loader import STDLIB, TRACED_LIBRARIES, template

SERVER, CLIENT = 2, 3
MAX_SUSPECTS = 6
QUIET_SHARE = 0.2  # the first fifth of the recording has to be from before the incident
CURVE_POINTS = 41


class CaptureError(ValueError):
    """The replica can't be built from this, and the message says why."""


# --- traces ------------------------------------------------------------------------


def read_spans(path: Path) -> list[dict]:
    """OTLP/JSON: one export request, or one per line as the Collector writes them."""
    raw = path.read_bytes()
    text = (gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw).decode()
    try:
        exports = [json.loads(text)]
    except json.JSONDecodeError:
        exports = [json.loads(line) for line in text.splitlines() if line.strip()]
    spans = []
    for export in exports:
        for resource in export.get("resourceSpans", []):
            service = _attributes(resource.get("resource", {})).get("service.name", "unknown")
            for scope in resource.get("scopeSpans", []):
                spans.extend(_span(service, s) for s in scope.get("spans", []))
    if not spans:
        raise CaptureError(f"{path} has no OTLP spans")
    return spans


def _attributes(item: dict) -> dict:
    return {a["key"]: next(iter(a["value"].values()), None) for a in item.get("attributes", [])}


def _span(service: str, s: dict) -> dict:
    a = _attributes(s)
    failure = str(a.get("error.type", ""))
    for event in s.get("events", []):
        failure = failure or str(_attributes(event).get("exception.type", ""))
    status = a.get("http.response.status_code", a.get("http.status_code"))
    url = str(a.get("url.full") or a.get("http.url") or a.get("url.path") or a.get("http.target") or "")
    kind = s.get("kind", 0)
    return {
        "service": service,
        "id": s["spanId"],
        "parent": s.get("parentSpanId"),
        "kind": {"SPAN_KIND_SERVER": SERVER, "SPAN_KIND_CLIENT": CLIENT}.get(kind, kind),
        "start": int(s["startTimeUnixNano"]) / 1e9,
        "end": int(s["endTimeUnixNano"]) / 1e9,
        "method": a.get("http.request.method", a.get("http.method")),
        "path": "/" + url.split("://", 1)[-1].partition("/")[2] if "://" in url else url,
        "route": a.get("http.route"),
        "status": int(status) if status is not None else None,
        "database": "db.system" in a or "db.system.name" in a,
        "statement": a.get("db.query.text", a.get("db.statement")),
        "failed": s.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR") or bool(failure),
        "timed_out": "timeout" in failure.lower(),
    }


def read_requests(spans: list[dict], service: str) -> tuple[list[dict], list[dict]]:
    """The requests the service received, as its callers saw them, and the calls it made."""
    by_id = {s["id"]: s for s in spans}
    own = [s for s in spans if s["service"] == service]
    if not own:
        names = ", ".join(sorted({s["service"] for s in spans}))
        raise CaptureError(f"no spans from {service!r}. The traces have: {names}")
    entries = [s for s in own if s["kind"] == SERVER]
    served = {s["parent"] for s in entries}
    # Callers that gave up may have no server span at all, or one that ends much later.
    lost = [
        s
        for s in spans
        if s["kind"] == CLIENT
        and s["service"] != service
        and s["id"] not in served
        and s["method"]
        and s["failed"]
    ]
    children: dict[str, float] = defaultdict(float)
    calls = [s for s in own if s["kind"] == CLIENT and (s["method"] or s["statement"])]
    for c in calls:
        children[c["parent"]] += c["end"] - c["start"]
    rows = []
    for s in entries:
        if s["method"] not in ("GET", "HEAD"):
            raise CaptureError(
                f"{s['method']} {s['path']}: only GET requests can be replayed, because traces "
                "don't record request bodies"
            )
        caller = by_id.get(s["parent"])
        seen = caller if caller and caller["kind"] == CLIENT and caller["service"] != service else s
        rows.append(
            {
                "at": seen["start"],
                "seconds": seen["end"] - seen["start"],
                "path": s["path"],
                "route": s["route"],
                "failed": seen["status"] is None and seen["failed"] or (seen["status"] or 200) >= 500,
                "gave_up": seen is not s and seen["status"] is None and seen["timed_out"],
                "own": max(0.0, s["end"] - s["start"] - children[s["id"]]),
            }
        )
    rows += [
        {
            "at": s["start"],
            "seconds": s["end"] - s["start"],
            "path": s["path"],
            "route": None,
            "failed": True,
            "gave_up": s["timed_out"],
            "own": 0.0,
        }
        for s in lost
    ]
    rows.sort(key=lambda r: r["at"])
    return rows, sorted(calls, key=lambda c: c["start"])


# --- the outside world ----------------------------------------------------------------


def _dependency(call: dict) -> str:
    if call["database"]:
        return "database"
    return f"{call['method']} {template(call['path'])}"


def _outcome(call: dict) -> str:
    if call["timed_out"]:
        return "hang"
    if call["status"] is None and call["failed"]:
        return "refused"
    return "error" if (call["status"] or 200) >= 500 else "ok"


def _curve(seconds: list[float]) -> list[float]:
    """The latency distribution as evenly spaced quantiles."""
    ordered = sorted(seconds)
    return [
        round(ordered[round(i * (len(ordered) - 1) / (CURVE_POINTS - 1))], 5) for i in range(CURVE_POINTS)
    ]


def _profile(calls: list[dict], fallback: list[float]) -> dict:
    kinds = defaultdict(list)
    for c in calls:
        kinds[_outcome(c)].append(c)
    outcomes = []
    for kind in ("hang", "refused", "error"):
        if kinds[kind]:
            row = {
                "kind": kind,
                "share": round(len(kinds[kind]) / len(calls), 5),
                "seconds": round(statistics.median(c["end"] - c["start"] for c in kinds[kind]), 4),
            }
            if kind == "error":
                row["status"] = Counter(c["status"] for c in kinds[kind]).most_common(1)[0][0]
            outcomes.append(row)
    ok = [c["end"] - c["start"] for c in kinds["ok"]]
    return {"outcomes": outcomes, "latency": _curve(ok) if ok else fallback}


def _bad_share(calls: list[dict]) -> float:
    return sum(_outcome(c) != "ok" for c in calls) / len(calls) if calls else 0.0


def _changed(calls: list[dict], start: float, end: float) -> float | None:
    """When a dependency started to misbehave, or None if it never clearly did."""
    quiet_until = start + QUIET_SHARE * (end - start)
    before = [c for c in calls if c["start"] < quiet_until]
    after = [c for c in calls if c["start"] >= quiet_until]
    if len(before) < 20 or len(after) < 20:
        return None
    usual = statistics.median(c["end"] - c["start"] for c in before)

    def odd(c: dict) -> bool:
        return _outcome(c) != "ok" or c["end"] - c["start"] > max(5 * usual, usual + 0.25)

    # The split that best separates odd calls from ordinary ones (one change point).
    flags = [odd(c) for c in calls]
    total, seen, best, at = sum(flags), 0, 0.0, None
    for i, flag in enumerate(flags):
        if flag and i:
            gap = (total - seen) / (len(flags) - i) - seen / i
            score = gap * (i * (len(flags) - i)) ** 0.5
            if gap >= 0.05 and score > best:
                best, at = score, calls[i]["start"]
        seen += flag
    return at


# --- the code -------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", *args], cwd=repo, capture_output=True, text=True
    )
    if done.returncode:
        raise CaptureError(done.stderr.strip() or f"git {args[0]} failed")
    return done.stdout


def read_tree(repo: Path, ref: str) -> patching.Tree:
    names = _git(repo, "ls-tree", "-r", "--name-only", ref).splitlines()
    keep = [n for n in names if n.endswith((".py", ".md", ".txt", ".toml")) and not n.startswith("tests/")]
    return {n: _git(repo, "show", f"{ref}:{n}") for n in keep}


def read_commits(repo: Path, base: str, head: str, tree: patching.Tree) -> list[dict]:
    """The commits as diffs that apply in any combination, newest first."""
    listed = _git(
        repo, "log", "--reverse", "--no-merges", "--format=%H%x09%ct%x09%ae%x09%s", f"{base}..{head}"
    )
    commits = []
    for line in listed.splitlines():
        sha, when, email, subject = line.split("\t", 3)
        files = _git(repo, "show", "--format=", "--name-only", sha).split()
        commits.append(
            {
                "hash": sha[:7],
                "author": email,
                "timestamp": iso_z(datetime.fromtimestamp(int(when), UTC)),
                "message": subject,
                "files_changed": files,
                "patch": _git(repo, "show", "--format=", "--no-color", "--no-ext-diff", sha),
            }
        )
    if not commits:
        raise CaptureError(f"there are no commits between {base} and {head}")
    code = [c for c in commits if any(f.endswith(".py") for f in c["files_changed"])]
    if len(code) > MAX_SUSPECTS:
        raise CaptureError(
            f"{len(code)} commits change code, and at most {MAX_SUSPECTS} can be replayed in every "
            "combination. Pick a later --base, or use app.lab.prove, which searches instead"
        )
    for size in range(1, len(commits) + 1):
        for some in combinations(commits, size):
            try:
                result = tree
                for c in some:
                    result = patching.apply(result, c["patch"])
            except patching.PatchError:
                names = ", ".join(c["hash"] for c in some)
                raise CaptureError(
                    f"these commits don't apply without the ones between them: {names}. They touch "
                    "the same lines, so squash them or pick a later --base"
                ) from None
    return commits[::-1]


def check_code(tree: patching.Tree) -> tuple[str, str]:
    """(entry module, app variable), or a CaptureError listing everything unsupported."""
    problems, apps = [], []
    local = {p.split("/")[0].removesuffix(".py") for p in tree if p.endswith(".py")}
    for path, text in tree.items():
        if not path.endswith(".py"):
            continue
        for node in ast.walk(ast.parse(text)):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else ([node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else [])
            )
            for name in names:
                top = name.partition(".")[0]
                if top not in STDLIB | TRACED_LIBRARIES | local:
                    problems.append(f"{path}:{node.lineno} imports {name}")
            if isinstance(node, ast.AsyncFunctionDef):
                problems.append(f"{path}:{node.lineno} async def {node.name}")
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and getattr(node.value.func, "id", getattr(node.value.func, "attr", "")) == "FastAPI"
                and isinstance(node.targets[0], ast.Name)
            ):
                module = path.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
                apps.append((module, node.targets[0].id))
    if problems:
        raise CaptureError("the replica can't run this code yet:\n  " + "\n  ".join(problems))
    if len(apps) != 1:
        raise CaptureError(f"expected one `app = FastAPI()`, found {len(apps)}")
    return apps[0]


# --- putting it together ----------------------------------------------------------------


def _step(seconds: float) -> int:
    return next((s for s in (5, 10, 15, 30, 60) if seconds / s <= 24), 300)


def build(
    repo: Path, base: str, head: str, traces: Path, service: str, name: str, env: dict[str, str]
) -> dict:
    """Everything the lab needs, derived from the repo and the traces alone."""
    tree = read_tree(repo, base)
    entry, app = check_code(read_tree(repo, head))
    commits = read_commits(repo, base, head, tree)
    spans = read_spans(traces)
    requests, calls = read_requests(spans, service)

    start = int(requests[0]["at"])
    step = _step(requests[-1]["at"] - start)
    minutes = int((requests[-1]["at"] - start) // step) * step / 60
    end = start + minutes * 60
    requests = [r for r in requests if r["at"] < end]
    calls = [c for c in calls if c["start"] < end]
    quiet_until = start + QUIET_SHARE * (end - start)
    quiet = [r for r in requests if r["at"] < quiet_until]

    dependencies, conditions, share = {}, [], None
    grouped = defaultdict(list)
    for c in calls:
        grouped[_dependency(c)].append(c)
    for key, rows in grouped.items():
        at = _changed(rows, start, end)
        before = [c for c in rows if at is None or c["start"] < at]
        profile = _profile(before, [])
        dependencies[key] = {"quiet": profile, "incident": profile, "calls": len(rows)}
        if at is None:
            continue
        after = [c for c in rows if c["start"] >= at]
        worse = dependencies[key]["incident"] = _profile(after, profile["latency"])
        share = share or _bad_share(after) or None
        conditions.append(_condition(key, at, worse, _bad_share(before), step))

    metrics = _metrics(requests, start, end, step, quiet)
    waits = [r["seconds"] for r in requests if r["gave_up"]]
    patience = round(statistics.median(waits), 1) if waits else 30.0
    routes = defaultdict(list)
    for r in quiet:
        routes[r["route"]].append(r["own"])
    paths = sorted({r["path"] for r in requests})
    index = {p: i for i, p in enumerate(paths)}
    traffic = {
        "entry": entry,
        "app": app,
        "workers": 1,
        "env": env,
        "dependencies": dependencies,
        "paths": paths,
        "own_seconds": {k: round(statistics.median(v), 5) for k, v in routes.items() if k},
        "arrivals": [[round(r["at"] - start, 3), index[r["path"]]] for r in requests],
    }
    errors = metrics["series"]["error_rate_pct"]
    peak = max(errors)
    first = datetime.fromtimestamp(start, UTC)
    detected = datetime.fromtimestamp(end, UTC)
    return {
        "tree": tree,
        "traffic": traffic,
        "bundle": {
            "scenario": {
                "repo": name,
                "window": {"start": iso_z(first), "minutes": minutes},
                "step_seconds": step,
                "scale": 1,
                "rollout_minutes": 0,
                "params": {
                    "client_timeout_s": patience,
                    "background_error_rate": 0,
                    "traffic_times": 1.0,
                    **({"bad_share": round(share, 5)} if share else {}),
                },
                "conditions": conditions,
                "fixes": [],
                **_probes(share),
                "guard": {
                    "title": f"{service} survives the conditions of {first:%d %B %Y}",
                    "max_error_pct": round(max(2.0, metrics["baseline"]["error_rate_pct"] + 2), 1),
                },
                "assumptions": _assumptions(calls, requests, dependencies, patience),
            },
            "metrics": metrics,
            "commits": commits,
            "traffic": {
                "requests_per_minute": metrics["baseline"]["requests_per_min"],
                "unique_users_per_minute": 0,
                "conversion_rate": 0.0,
                "average_order_value_usd": 0.0,
            },
            "incident": {
                "external_id": f"INC-{detected:%Y-%m%d}",
                "detected_at": iso_z(detected),
                "service": service,
                "repo": name,
                "severity": "SEV1" if peak >= 50 else "SEV2",
                "alert": f"{service} is failing up to {peak:.0f}% of requests "
                f"(baseline {metrics['baseline']['error_rate_pct']:g}%)",
                "signals": [c["evidence"] for c in conditions],
            },
            "source": {
                "spans": len(spans),
                "requests": len(requests),
                "calls": len(calls),
                "commits": len(commits),
                "dependencies": sorted(dependencies),
            },
        },
    }


def _condition(key: str, at: float, worse: dict, usual_bad: float, step: int) -> dict:
    hung = sum(o["share"] for o in worse["outcomes"] if o["kind"] == "hang")
    failed = sum(o["share"] for o in worse["outcomes"] if o["kind"] != "hang")
    typical = worse["latency"][CURVE_POINTS // 2]
    parts = [
        text
        for share, text in (
            (hung, f"{100 * hung:.0f}% of calls get no answer in time"),
            (failed, f"{100 * failed:.0f}% of calls fail"),
        )
        if share >= 0.005
    ] or [f"calls take {typical * 1000:,.0f}ms"]
    clock = datetime.fromtimestamp(at, UTC)
    what = "the database" if key == "database" else f"`{key}`"
    return {
        "id": f"slow:{key}",
        "label": "Slow database" if key == "database" else f"Trouble at {key}",
        "short": f"slowdown in {'the database' if key == 'database' else key.split('/')[1]}",
        "from": iso_z(clock.replace(microsecond=0)),
        "detail": f"From {clock:%H:%M:%S}, {' and '.join(parts)}.",
        "evidence": f"{what}: {' and '.join(parts)} from {clock:%H:%M:%S}, up from {100 * usual_bad:.0f}%",
    }


def _probes(share: float | None) -> dict:
    """What to vary, to find where the finding stops holding."""
    if share is None:
        return {
            "sweep": {
                "param": "traffic_times",
                "label": "Traffic, compared with the recording",
                "unit": "x",
                "values": [0.5, 0.75, 1.0, 1.25, 1.5],
            },
            "stress": {"label": "Half as much traffic again", "params": {"traffic_times": 1.5}},
        }
    values = sorted(
        {round(share * k, 3) for k in (0, 0.25, 0.5, 0.75, 1.0)} | {round(min(1.0, share * 1.4), 3)}
    )
    return {
        "sweep": {
            "param": "bad_share",
            "label": "Share of dependency calls that fail or hang",
            "unit": "%",
            "values": values,
        },
        "stress": {
            "label": "The dependency fails 1.4 times as often",
            "params": {"bad_share": round(min(1.0, share * 1.4), 3)},
        },
    }


def _metrics(requests: list[dict], start: float, end: float, step: int, quiet: list[dict]) -> dict:
    buckets = [[] for _ in range(round((end - start) / step))]
    for r in requests:
        buckets[int((r["at"] - start) // step)].append(r)

    def p95(rows: list[dict]) -> int:
        ordered = sorted(r["seconds"] for r in rows)
        return round(1000 * ordered[int(0.95 * (len(ordered) - 1))]) if ordered else 0

    baseline = round(100 * sum(r["failed"] for r in quiet) / len(quiet), 2)
    if baseline > 5:
        raise CaptureError(
            f"{baseline}% of requests fail in the first fifth of the recording. Start it earlier, "
            "so there is a healthy period to compare with"
        )
    window = [iso_z(datetime.fromtimestamp(t, UTC)) for t in (start, end)]
    return {
        "window": "/".join(window),
        "interval_seconds": step,
        "series": {
            "error_rate_pct": [
                round(100 * sum(r["failed"] for r in b) / len(b), 2) if b else 0.0 for b in buckets
            ],
            "requests_per_min": [round(len(b) * 60 / step) for b in buckets],
            "p95_latency_ms": [p95(b) for b in buckets],
        },
        "baseline": {
            "error_rate_pct": baseline,
            "p95_latency_ms": p95(quiet),
            "requests_per_min": round(len(quiet) * 60 / (QUIET_SHARE * (end - start))),
        },
    }


def _assumptions(calls: list[dict], requests: list[dict], dependencies: dict, patience: float) -> list[str]:
    out = [
        "Traffic is the recorded requests, at the times they arrived.",
        "Dependencies behave the same however the service calls them, so load they'd feel from retries isn't "
        "modelled.",
        "The replica runs one process with FastAPI's default of 40 worker threads.",
        "What responses contained isn't in traces. Code that branches on it isn't covered.",
        "Every commit was live before the recording began.",
    ]
    longest = max((c["end"] - c["start"] for c in calls if c["timed_out"]), default=None)
    if longest:
        out.insert(1, f"A call that got no answer within {longest:.0f}s is treated as never answering.")
    if any(r["gave_up"] for r in requests):
        out.insert(1, f"Callers give up after {patience:g}s, as they did in the recording.")
    return out


def install(built: dict, service: str) -> Path:
    """Write the generated incident where the lab and the app look for it."""
    folder = tools.CAPTURED_DIR / service
    shutil.rmtree(folder / "code", ignore_errors=True)
    for path, text in built["tree"].items():
        target = folder / "code" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    (folder / "traffic.json").write_text(json.dumps(built["traffic"], separators=(",", ":")) + "\n")
    (folder / "capture.json").write_text(json.dumps(built["bundle"], indent=1) + "\n")
    for cached in (experiment.scenarios, experiment._base_items, experiment.captured_traffic):
        cached.cache_clear()
    return folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="capture", description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument(
        "--base", required=True, help="the last ref you trust; every commit after it is a suspect"
    )
    parser.add_argument("--head", default="HEAD", help="what was running during the incident (default: HEAD)")
    parser.add_argument("--traces", type=Path, required=True, help="OTLP/JSON, plain or gzipped")
    parser.add_argument("--service", required=True, help="service.name in the traces")
    parser.add_argument("--name", help="owner/repo to show (default: the service)")
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="a setting the code reads at import, if a placeholder won't do",
    )
    args = parser.parse_args(argv)
    if "/" in args.service or args.service.startswith("."):
        parser.error("--service can't contain a slash or start with a dot")
    if args.service in experiment.scenarios() and not experiment.was_captured(args.service):
        parser.error(f"{args.service} is one of the bundled samples")
    try:
        built = build(
            args.repo,
            args.base,
            args.head,
            args.traces,
            args.service,
            args.name or args.service,
            dict(e.split("=", 1) for e in args.env),
        )
    except CaptureError as exc:
        print(f"capture: {exc}", file=sys.stderr)
        return 2
    folder = install(built, args.service)
    source = built["bundle"]["source"]
    print(
        f"Read {source['spans']:,} spans: {source['requests']:,} requests, "
        f"{source['calls']:,} outgoing calls, {len(source['dependencies'])} dependencies, "
        f"{source['commits']} commits."
    )
    for c in built["bundle"]["scenario"]["conditions"]:
        print(f"Found: {c['label']}. {c['detail']}")
    result = experiment.run(args.service)
    (folder / "result.json").write_text(json.dumps(result, separators=(",", ":")) + "\n")
    print(f"\n{'Check':28}{'Recorded':>16}{'Replayed':>16}")
    for check in result["fidelity"]["checks"]:
        note = "" if check["ok"] else "  no match"
        print(f"{check['name']:28}{check['recorded']:>16}{check['replayed']:>16}{note}")
    print(f"\n{result['headline']['title']} {result['headline']['detail'] or ''}")
    print(f"{result['receipt']['replays']} replays. Written to {folder}")
    return 0 if result["status"] == "reproduced" else 1


if __name__ == "__main__":
    sys.exit(main())
