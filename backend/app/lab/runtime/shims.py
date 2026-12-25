"""Stand-ins for the libraries the replica services import.

Real `httpx` or SQLAlchemy can't run on a virtual clock, so services get these
instead. They copy the behaviour that matters to an outage: httpx's per-read
timeout and 5s default, a bounded connection pool with a checkout timeout, and
CPU that saturates. They have not been checked against the real libraries.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import types

from greenlet import getcurrent
from kernel import Resource


def _module(name: str, **attrs) -> types.ModuleType:
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    return module


# --- httpx -------------------------------------------------------------------

class HTTPError(Exception):
    pass


class TransportError(HTTPError):
    pass


class ConnectError(TransportError):
    pass


class TimeoutException(TransportError):
    pass


class ReadTimeout(TimeoutException):
    pass


class PoolTimeout(TimeoutException):
    pass


class HTTPStatusError(HTTPError):
    pass


class Timeout:
    def __init__(self, timeout=5.0, *, connect=None, read=None, write=None, pool=None) -> None:
        self.read = read if read is not None else timeout
        self.pool = pool if pool is not None else timeout


class Limits:
    def __init__(self, max_connections=None, max_keepalive_connections=None, keepalive_expiry=5.0):
        self.max_connections = max_connections


class Response:
    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body

    def raise_for_status(self) -> Response:
        if self.status_code >= 400:
            raise HTTPStatusError(f"HTTP {self.status_code} from upstream")
        return self


_UNSET = object()


def make_httpx(world) -> types.ModuleType:
    class Client:
        def __init__(self, timeout=5.0, limits=None, base_url="", **_ignored) -> None:
            self._base = str(base_url).rstrip("/")
            self._timeout = timeout if isinstance(timeout, Timeout) else Timeout(timeout)
            cap = limits.max_connections if limits else None
            self._slots = Resource(world.kernel, world.scaled(cap)) if cap else None

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def close(self) -> None:
            pass

        def request(self, method, url, *, timeout=_UNSET, **kwargs) -> Response:
            limit = self._timeout
            if timeout is not _UNSET:
                limit = timeout if isinstance(timeout, Timeout) else Timeout(timeout)
            if self._slots and not self._slots.acquire(limit.pool):
                raise PoolTimeout("timed out waiting for a free connection")
            try:
                latency, status, body = world.upstream(self._base + url, getcurrent().req, method)
                if limit.read is not None and latency > limit.read:
                    world.kernel.sleep(limit.read)
                    raise ReadTimeout("The read operation timed out")
                world.kernel.sleep(latency)
                if status == 0:
                    raise ConnectError("connection failed")
                return Response(status, body)
            finally:
                if self._slots:
                    self._slots.release()

        def get(self, url, **kwargs):
            return self.request("GET", url, **kwargs)

        def post(self, url, **kwargs):
            return self.request("POST", url, **kwargs)

    return _module(
        "httpx", Client=Client, Timeout=Timeout, Limits=Limits, HTTPError=HTTPError,
        TransportError=TransportError, ConnectError=ConnectError, TimeoutException=TimeoutException,
        ReadTimeout=ReadTimeout, PoolTimeout=PoolTimeout, HTTPStatusError=HTTPStatusError,
        get=lambda url, **kw: Client().get(url, **kw),
        post=lambda url, **kw: Client().post(url, **kw),
    )


# --- acme: the company's internal platform library ----------------------------

class QueuePoolTimeout(Exception):
    pass


class Order:
    def __init__(self, order_id) -> None:
        self.id = order_id
        self.total = 86.5
        self.items = [{"sku": "widget", "qty": 1}]

    def to_payload(self) -> dict:
        return {"order_id": self.id, "amount": self.total}

    def mark_authorized(self, auth_id) -> dict:
        return {"order_id": self.id, "auth_id": auth_id}


class _Session:
    def __init__(self, world) -> None:
        self._world = world

    def get_order(self, order_id) -> Order:
        self._world.kernel.sleep(0.004)
        return Order(order_id)

    def add(self, row) -> None:
        self._world.kernel.sleep(0.003)


def make_acme(world) -> dict[str, types.ModuleType]:
    class Database:
        def __init__(self, pool_size, max_overflow=10, pool_timeout=30.0) -> None:
            self._limit = f"QueuePool limit of size {pool_size} overflow {max_overflow} reached"
            self._timeout = pool_timeout
            self._pool = Resource(world.kernel, world.scaled(pool_size + max_overflow))
            world.pools.append(self._pool)

        def session(self):
            return _Checkout(self)

    class _Checkout:
        def __init__(self, database) -> None:
            self._db = database
            self._held = False

        def __enter__(self) -> _Session:
            if not self._db._pool.acquire(self._db._timeout):
                raise QueuePoolTimeout(
                    f"{self._db._limit}, connection timed out, timeout {self._db._timeout:.2f}"
                )
            self._held = True
            return _Session(world)

        def __exit__(self, *exc) -> bool:
            self.release()
            return False

        def release(self) -> None:
            if self._held:
                self._held = False
                self._db._pool.release()

    class TTLCache:
        def __init__(self, ttl_seconds) -> None:
            self._ttl = ttl_seconds

        # What was cached before the replay starts comes from the recorded hit rate.
        def get(self, key):
            return 9.5 if getcurrent().req.fate("cache") < world.params.get("cache_hit_rate", 0) else None

        def set(self, key, value) -> None:
            pass

    class Histogram:
        def __init__(self, name, documentation, labelnames=()) -> None:
            self.labelnames = labelnames

    page_cache: dict = {}

    def render(template, cache_for=None, **context) -> str:
        """Render a template on a pod's CPU, or serve it from the edge cache."""
        hit = page_cache.get(template)
        if cache_for and hit is not None and world.kernel.now - hit < cache_for:
            return "cached"
        if cache_for:
            page_cache[template] = world.kernel.now
        world.burn_cpu()
        return "rendered"

    log = _module("acme.log", info=lambda *a, **k: None, warning=lambda *a, **k: None)
    parts = {
        "acme.db": _module("acme.db", Database=Database, QueuePoolTimeout=QueuePoolTimeout),
        "acme.log": log,
        "acme.queue": _module("acme.queue", enqueue=lambda *a, **k: None),
        "acme.cache": _module("acme.cache", TTLCache=TTLCache),
        "acme.files": _module("acme.files", load_csv=lambda name: {str(d): f"Z{d}" for d in range(10)}),
        "acme.metrics": _module("acme.metrics", Histogram=Histogram),
        "acme.web": _module("acme.web", render=render),
    }
    acme = _module("acme", **{name.split(".")[1]: module for name, module in parts.items()})
    acme.__path__ = []
    return {"acme": acme, **parts}


# --- flask -------------------------------------------------------------------

def make_flask() -> types.ModuleType:
    class _Request:
        def get_json(self, force=False):
            return getcurrent().req.params["json"]

    class Flask:
        def __init__(self, name) -> None:
            self.routes: dict = {}

        def _route(self, path):
            def register(fn):
                self.routes[path] = fn
                return fn

            return register

        get = post = _route

    def jsonify(*args, **kwargs):
        return args[0] if args else kwargs

    return _module("flask", Flask=Flask, request=_Request(), jsonify=jsonify)


# --- signatures, os, time -----------------------------------------------------

def sign(payload: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode(), payload, hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def _verify_signature(payload: bytes, header: str, secret: str) -> bool:
    return hmac.compare_digest(sign(payload, secret), header)


def make_all(world) -> dict[str, types.ModuleType]:
    kernel = world.kernel
    clock = lambda: world.epoch + kernel.now  # noqa: E731
    env = dict(world.params.get("env", {}))
    return {
        "httpx": make_httpx(world),
        "flask": make_flask(),
        "sigverify": _module("sigverify", verify_signature=_verify_signature),
        "sigverify2": _module("sigverify2", verify_signature=_verify_signature),
        "os": _module("os", environ=env, getenv=env.get),
        "time": _module(
            "time", time=clock, monotonic=lambda: kernel.now, perf_counter=lambda: kernel.now,
            sleep=kernel.sleep,
        ),
        **make_acme(world),
    }
