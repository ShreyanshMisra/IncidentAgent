"""Runs a batch of replays in a locked-down child process.

Reads one JSON job on stdin, writes one JSON line per finished world on stdout.
Started by app/lab/runner.py with an empty environment; see `lock_down`.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import struct
import sys
import traceback
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from greenlet import getcurrent  # noqa: E402
from kernel import Kernel, Resource  # noqa: E402
from loader import TreeLoader  # noqa: E402
from services import MODELS  # noqa: E402
from shims import make_all  # noqa: E402
from traced import ReplicaGap, Traced  # noqa: E402
from traced import make_all as make_traced  # noqa: E402

CLIENT_TIMEOUT_S = 30.0  # when callers give up, unless the replica says; it counts as a 504
FATES = ("arrival", "background", "latency", "stall", "partner", "zone", "carrier", "carrier_mode",
         "cache", "cart")
_UNPACK = struct.Struct(f">{len(FATES)}I").unpack
_INDEX = {name: i for i, name in enumerate(FATES)}


class Request:
    """One caller. Its luck is fixed by (seed, id), never by what else happens,

    so every world serves exactly the same traffic and any difference between
    two worlds comes from the change under test.
    """

    __slots__ = ("id", "seed", "_fates", "params")

    def __init__(self, seed: int, id_: int) -> None:
        self.id = id_
        self.seed = seed
        digest = hashlib.blake2b(f"{seed}:{id_}".encode(), digest_size=4 * len(FATES)).digest()
        self._fates = _UNPACK(digest)
        self.params: dict = {}

    def fate(self, name: str) -> float:
        return self._fates[_INDEX[name]] / 2**32

    def draw(self, label: str) -> float:
        """Luck for something there may be several of, such as each retry."""
        digest = hashlib.blake2b(f"{self.seed}:{self.id}:{label}".encode(), digest_size=4).digest()
        return int.from_bytes(digest) / 2**32


def _service_frame(exc: BaseException) -> str:
    """Where in the service's own code this surfaced. Replica paths are relative."""
    where = ""
    for frame, line in traceback.walk_tb(exc.__traceback__):
        if not frame.f_code.co_filename.startswith("/"):
            where = f" at {frame.f_code.co_filename}:{line} in {frame.f_code.co_name}"
    return where


class World:
    def __init__(self, job: dict, spec: dict, trees: dict) -> None:
        self.kernel = Kernel()
        self.params = {**job["params"], **spec.get("params", {})}
        self.epoch = job["epoch"]
        self.scale = job["scale"]
        self.step = job["step_seconds"]
        # A world can replay just part of the incident; the clock stays absolute.
        self.start, self.end = spec.get("window") or (0, job["duration_seconds"])
        self.conditions = {c["id"]: c for c in job["conditions"] if c["id"] in spec["conditions"]}
        self.seed = spec.get("seed", job["seed"])
        self.pools: list[Resource] = []
        self.client_timeout = self.params.get("client_timeout_s", CLIENT_TIMEOUT_S)
        self.model = Traced(self) if "traced" in self.params else MODELS[job["service"]](self)
        self.gap: str | None = None
        self.trees = trees
        self.versions = spec["versions"]
        self.entry = None
        self.loaded: list[dict[str, str | None]] = []
        self.cpu: Resource | None = None
        self.records: list[tuple[int, int, float]] = []
        self.samples: Counter = Counter()
        self.pool_peaks: dict[int, int] = {}

    # What services and shims ask of the world -------------------------------

    def scaled(self, capacity: int) -> int:
        return max(1, round(capacity * self.scale))

    def active(self, condition: str) -> bool:
        c = self.conditions.get(condition)
        return c is not None and c["from"] <= self.kernel.now < c.get("until", math.inf)

    def upstream(self, url: str, req, method: str):
        return self.model.upstream(url, req, method)

    def burn_cpu(self) -> None:
        if not self.cpu.acquire(self.params["queue_timeout_s"]):
            raise RuntimeError("503 no healthy upstream: request queue timed out")
        try:
            self.kernel.sleep(self.params["render_cpu_s"])
        finally:
            self.cpu.release()

    # Running ----------------------------------------------------------------

    def deploy(self, tree_id: str) -> None:
        shims = make_all(self)
        if "traced" in self.params:
            shims = make_traced(self, shims)
        loader = TreeLoader(self.trees[tree_id], shims)
        self.entry = loader.load(self.model.entry)
        self.loaded.append(loader.touched)
        replicas = getattr(getattr(loader._modules.get("src"), "deploy", None), "REPLICAS", None)
        if replicas:
            self.cpu = Resource(self.kernel, self.scaled(replicas))

    def serve(self, req: Request) -> None:
        getcurrent().req = req
        started = self.kernel.now
        try:
            if hasattr(self.model, "prepare"):
                self.model.prepare(req)
            result = self.model.call(self.entry, req)
            status = result[1] if isinstance(result, tuple) else 200
            if req.fate("background") < self.params["background_error_rate"]:
                status = 500
        except ReplicaGap as exc:
            self.gap = self.gap or str(exc)
            return
        except Exception as exc:
            status = 500
            self.samples[f"{type(exc).__name__}: {exc}{_service_frame(exc)}"] += 1
        latency = self.kernel.now - started
        if latency > self.client_timeout:
            status, latency = 504, self.client_timeout
            self.samples[f"504: caller gave up after {self.client_timeout:g}s"] += 1
        self.records.append((req.id, status, latency))

    def _sample_pool(self) -> None:
        bucket = int(self.kernel.now // self.step)
        used = max((p.in_use for p in self.pools), default=0)
        self.pool_peaks[bucket] = max(self.pool_peaks.get(bucket, 0), used)

    def rate(self, t: float) -> float:
        rate = self.params["requests_per_minute"] / 60 * self.scale
        for c in self.conditions.values():
            if c["from"] <= t < c.get("until", math.inf):
                rate *= c.get("traffic_multiplier", 1)
        return rate

    def run(self) -> dict:
        kernel = self.kernel
        kernel.now = self.start
        live = [v for v in self.versions if v["at"] <= self.start][-1]
        self.deploy(live["tree"])
        for version in self.versions:
            if version["at"] > self.start:
                kernel.at(version["at"], self.deploy, version["tree"])
        slots: dict[int, float] = {}  # each request's nominal send time, by id
        if isinstance(self.model, Traced):
            for i, (at, path) in enumerate(self.model.arrivals()):
                if self.start <= at < self.end:
                    req = Request(self.seed, i)
                    req.params["path"] = path
                    kernel.spawn(at, self.serve, req)
                    slots[i] = at
        else:
            t = float(self.start)
            while t < self.end:
                gap = 1 / self.rate(t)
                req = Request(self.seed, len(slots))
                kernel.spawn(t + gap * req.fate("arrival"), self.serve, req)
                slots[req.id] = t
                t += gap
        for tick in range(int(self.start), int(self.end), 5):
            kernel.at(tick, self._sample_pool)
        kernel.run(self.end + self.client_timeout)
        if self.gap:
            raise RuntimeError(self.gap)
        finished = {r[0] for r in self.records}
        for req_id in slots:  # still hanging when the replay ended
            if req_id not in finished:
                self.records.append((req_id, 504, self.client_timeout))
        return self.report(slots)

    def report(self, slots: dict[int, float]) -> dict:
        self.records.sort()
        digest = hashlib.sha256()
        buckets: dict[int, list] = {}
        for req_id, status, latency in self.records:
            digest.update(f"{req_id}:{status}:{latency:.4f};".encode())
            buckets.setdefault(int(slots[req_id] // self.step), []).append((status >= 500, latency))
        series = []
        for i in range(int(self.start // self.step), math.ceil(self.end / self.step)):
            rows = buckets.get(i, [])
            latencies = sorted(r[1] for r in rows)
            series.append({
                "t": i * self.step,
                "requests": len(rows),
                "errors": sum(r[0] for r in rows),
                "p95_ms": round(latencies[int(0.95 * (len(latencies) - 1))] * 1000) if rows else None,
                "connections": round(self.pool_peaks.get(i, 0) / self.scale) if self.pools else None,
            })
        return {
            "outcome": digest.hexdigest(),
            "series": series,
            "errors_seen": [{"message": m, "count": c} for m, c in self.samples.most_common(3)],
        }


def lock_down(cpu_seconds: int) -> None:
    """Drop what replica code never needs. Defence in depth, not a jail.

    The import allowlist and stripped builtins (loader.py) come first; this
    stops the process itself from touching files, sockets, or other programs.
    """
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    denied = ("socket.", "subprocess.", "os.", "shutil.", "ctypes.", "pty.", "urllib.", "webbrowser.")

    def guard(event: str, args) -> None:
        if event.startswith(denied) or (event == "open" and not _is_stdlib_read(args)):
            raise PermissionError(f"replica code may not use {event}")

    sys.addaudithook(guard)


_PREFIXES = tuple({os.path.realpath(p) for p in (sys.prefix, sys.base_prefix)})


def _is_stdlib_read(args) -> bool:
    path, mode = args[0], args[1]
    if not isinstance(path, str) or mode not in ("r", "rb", None):
        return False
    return os.path.realpath(path).startswith(_PREFIXES)


class Memo:
    """Skips a world that can't differ from one already run.

    A service's behaviour depends only on the files it loaded. If another world
    would load the same contents, at the same times, under the same conditions,
    its outcome is the same, so the result is reused.
    """

    def __init__(self, trees: dict) -> None:
        self.trees = trees
        self.runs: list[tuple[tuple, list, dict]] = []

    @staticmethod
    def _key(spec: dict) -> tuple:
        start = (spec.get("window") or (0, 0))[0]
        times = tuple(v["at"] for v in _effective(spec["versions"], start))
        rest = {k: spec.get(k) for k in ("conditions", "params", "seed", "window")}
        return times, json.dumps(rest, sort_keys=True)

    def lookup(self, spec: dict) -> dict | None:
        key = self._key(spec)
        versions = _effective(spec["versions"], (spec.get("window") or (0, 0))[0])
        for seen, loaded, result in self.runs:
            if seen == key and all(
                self.trees[v["tree"]].get(path) == text
                for v, touched in zip(versions, loaded, strict=True)
                for path, text in touched.items()
            ):
                return result
        return None

    def store(self, spec: dict, loaded: list, result: dict) -> None:
        self.runs.append((self._key(spec), loaded, result))


def _effective(versions: list[dict], start: float) -> list[dict]:
    """The version live at `start` (its exact age is irrelevant) and later deploys."""
    before = [v for v in versions if v["at"] <= start][-1]
    return [{"at": start, "tree": before["tree"]}, *(v for v in versions if v["at"] > start)]


def main() -> None:
    job = json.load(sys.stdin)
    lock_down(job.get("cpu_seconds", 60))
    memo = Memo(job["trees"])
    for spec in job["worlds"]:
        result = memo.lookup(spec)
        reused = result is not None
        if not reused:
            try:
                world = World(job, spec, job["trees"])
                result = world.run()
                memo.store(spec, world.loaded, result)
            except Exception as exc:  # the tree doesn't import: a build failure, not an outage
                result = {"build_error": f"{type(exc).__name__}: {exc}"}
        sys.stdout.write(json.dumps({"id": spec["id"], "reused": reused, **result}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
