"""A service known only by its code and its traces.

services.py describes hand-written replicas. Here the outside world comes from
app/lab/capture.py: the requests that arrived, at the times they arrived, and
how each dependency answered before and during the incident. Traces don't record
what a response contained, so code gets placeholder values.
"""

from __future__ import annotations

import inspect
import re
import types

from greenlet import getcurrent
from kernel import Resource
from loader import template
from services import Model

THREADS = 40  # AnyIO's default limit, which caps FastAPI's non-async handlers
NEVER = 86_400.0


class ReplicaGap(BaseException):
    """The code did something the recording can't answer. No verdict may be drawn."""


class Placeholder:
    """Stands in for data the traces don't hold. Any use of it gives more of the same."""

    def _same(self, *args, **kwargs):
        return self

    __getattr__ = __getitem__ = __call__ = __add__ = __radd__ = __sub__ = __rsub__ = _same
    __mul__ = __rmul__ = __truediv__ = __rtruediv__ = __enter__ = _same

    def __exit__(self, *exc) -> bool:
        return False

    def __iter__(self):
        return iter((self,))

    def __len__(self) -> int:
        return 1

    def __int__(self) -> int:
        return 1

    def __float__(self) -> float:
        return 1.0

    def __str__(self) -> str:
        return "placeholder"


class Traced(Model):
    def __init__(self, world) -> None:
        super().__init__(world)
        self.spec = world.params["traced"]
        self.entry = self.spec["entry"]
        self.threads = Resource(world.kernel, THREADS * self.spec["workers"])

    def arrivals(self) -> list[tuple[float, str]]:
        """Every request as recorded; `traffic_times` repeats some to add load."""
        times, out = self.world.params.get("traffic_times", 1.0), []
        for i, (t, path) in enumerate(self.spec["arrivals"]):
            whole, part = divmod(times * (i + 1), 1)
            copies = int(whole) - int(times * i // 1)
            out.extend((t, self.spec["paths"][path]) for _ in range(copies))
        return out

    def call(self, module, req):
        return getattr(module, self.spec["app"]).serve(req.params["path"], self)

    def depend(self, key: str, req) -> tuple[float, int]:
        """(seconds, status) for one call. Status 0 is a connection that failed."""
        d = self.spec["dependencies"].get(key)
        if d is None:
            known = ", ".join(sorted(self.spec["dependencies"])) or "none"
            raise ReplicaGap(f"the traces have no call to {key} (recorded: {known})")
        n = req.params[key] = req.params.get(key, 0) + 1  # each retry gets its own luck
        incident = self.world.active(f"slow:{key}")
        profile = d["incident" if incident else "quiet"]
        bad = profile["outcomes"]
        luck, spent = req.draw(f"{key}:{n}:outcome"), 0.0
        scale = 1.0
        if incident and "bad_share" in self.world.params:
            scale = self.world.params["bad_share"] / max(sum(b["share"] for b in bad), 1e-9)
        for b in bad:
            spent += b["share"] * scale
            if luck < spent:
                return (NEVER if b["kind"] == "hang" else b["seconds"]), b.get("status", 0)
        curve = profile["latency"]
        at = req.draw(f"{key}:{n}:latency") * (len(curve) - 1)
        low = int(at)
        return curve[low] + (at - low) * (curve[min(low + 1, len(curve) - 1)] - curve[low]), 200

    def upstream(self, url: str, req, method: str):
        path = "/" + url.split("://", 1)[-1].partition("/")[2]
        seconds, status = self.depend(f"{method} {template(path)}", req)
        return seconds, status, Placeholder()


# --- library stand-ins -----------------------------------------------------------


def _module(name: str, **attrs) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    return module


class HTTPException(Exception):
    def __init__(self, status_code: int, detail=None, headers=None) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class Depends:
    def __init__(self, dependency=None, **_ignored) -> None:
        self.dependency = dependency


class APIRouter:
    def __init__(self, prefix: str = "", **_ignored) -> None:
        self.prefix = prefix
        self.routes: list[tuple] = []

    def _route(self, path: str, **_ignored):
        def register(fn):
            pattern = "[^/]+".join(re.escape(p) for p in re.split(r"\{[^}]+\}", self.prefix + path))
            self.routes.append((self.prefix + path, re.compile(pattern + "$"), fn))
            return fn

        return register

    get = post = put = patch = delete = _route

    def include_router(self, router, prefix: str = "", **_ignored) -> None:
        for path, _, fn in router.routes:
            self._route(prefix + path)(fn)


class FastAPI(APIRouter):
    def __init__(self, **_ignored) -> None:
        super().__init__()

    def add_middleware(self, *_a, **_k) -> None:
        raise ReplicaGap("middleware isn't supported")

    middleware = exception_handler = on_event = add_middleware

    def serve(self, path: str, model: Traced):
        bare = path.split("?")[0]
        matched = next(((route, fn) for route, pattern, fn in self.routes if pattern.match(bare)), None)
        if matched is None:
            return None, 404
        route, fn = matched
        names = re.findall(r"\{([^}:]+)[^}]*\}", route)
        values = re.match("([^/]+)".join(re.escape(p) for p in re.split(r"\{[^}]+\}", route)) + "$", bare)
        found = dict(zip(names, values.groups(), strict=True))
        if not model.threads.acquire(None):
            raise RuntimeError("no worker thread")
        try:
            model.world.kernel.sleep(model.spec["own_seconds"].get(route, 0.0))
            return self._call(fn, found), 200
        except HTTPException as exc:
            return None, exc.status_code
        finally:
            model.threads.release()

    def _call(self, fn, found: dict):
        kwargs = {}
        for name, p in inspect.signature(fn).parameters.items():
            if name in found:
                kind = {"int": int, "float": float}.get(getattr(p.annotation, "__name__", p.annotation), str)
                kwargs[name] = kind(found[name])
            elif isinstance(p.default, Depends):
                kwargs[name] = self._call(p.default.dependency, found)
            elif p.default is p.empty:
                kwargs[name] = Placeholder()  # a body or query value, which traces don't record
        return fn(**kwargs)


def make_sqlalchemy(world) -> types.ModuleType:
    class TimeoutError(Exception):
        pass

    class Connection:
        def __init__(self, engine) -> None:
            self._engine = engine

        def __enter__(self):
            if not self._engine._pool.acquire(self._engine._timeout):
                raise TimeoutError(f"{self._engine._limit}, timeout {self._engine._timeout:.2f}")
            return self

        def __exit__(self, *exc) -> bool:
            self._engine._pool.release()
            return False

        def execute(self, *_args, **_kwargs):
            seconds, status = world.model.depend("database", getcurrent().req)
            world.kernel.sleep(seconds)
            if status != 200:
                raise RuntimeError("the database returned an error")
            return Placeholder()

        def commit(self) -> None:
            pass

        rollback = commit

    class Engine:
        def __init__(self, url, pool_size=5, max_overflow=10, pool_timeout=30.0, **_ignored) -> None:
            self._limit = (
                f"QueuePool limit of size {pool_size} overflow {max_overflow} reached, connection timed out"
            )
            self._timeout = pool_timeout
            self._pool = Resource(world.kernel, pool_size + max_overflow)
            world.pools.append(self._pool)

        def connect(self) -> Connection:
            return Connection(self)

        begin = connect

    exc = _module("sqlalchemy.exc", TimeoutError=TimeoutError)
    return _module("sqlalchemy", create_engine=Engine, text=lambda sql: sql, exc=exc)


class Environment(dict):
    """Settings aren't in traces either. One that isn't given reads as a placeholder name."""

    def __missing__(self, name: str) -> str:
        return f"http://{name.lower().replace('_', '-')}.invalid"

    def get(self, name, default=None):
        return self[name] if name in self else default


def make_all(world, shared: dict) -> dict[str, types.ModuleType]:
    env = Environment(world.params["traced"].get("env", {}))
    sqlalchemy = make_sqlalchemy(world)
    quiet = _module(
        "logging",
        getLogger=lambda *a: Placeholder(),
        basicConfig=lambda **k: None,
        INFO=20,
        WARNING=30,
        ERROR=40,
        DEBUG=10,
    )
    return {
        "httpx": shared["httpx"],
        "time": shared["time"],
        "logging": quiet,
        "os": _module("os", environ=env, getenv=env.get),
        "fastapi": _module(
            "fastapi", FastAPI=FastAPI, APIRouter=APIRouter, HTTPException=HTTPException, Depends=Depends
        ),
        "sqlalchemy": sqlalchemy,
        "sqlalchemy.exc": sqlalchemy.exc,
    }
