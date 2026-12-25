"""Load a service from an in-memory source tree, with a closed set of imports.

Each version of a service gets its own modules, so two versions can run side by
side in one replay (that's what a deploy is). Code can import its own files, the
shims, and a short list of pure standard-library modules. Nothing else resolves.
"""
from __future__ import annotations

import builtins
import importlib
import re
import types

STDLIB = frozenset(
    "__future__ base64 collections contextlib copy dataclasses datetime decimal enum functools hashlib "
    "heapq hmac itertools json math random re statistics string typing uuid".split()
)
# What a generated replica can import besides its own files (see traced.py).
TRACED_LIBRARIES = frozenset({"httpx", "time", "logging", "os", "fastapi", "sqlalchemy"})
_BLOCKED_BUILTINS = frozenset(
    "open eval exec compile input breakpoint help exit quit globals locals vars memoryview".split()
)

_SEGMENT_ID = re.compile(r"/(\d+|[0-9a-f]{8}-[0-9a-f-]{27}|[0-9a-f]{16,})(?=/|$)")


def template(path: str) -> str:
    """/prices/42?x=1 -> /prices/{id}, so calls about different things compare."""
    return _SEGMENT_ID.sub("/{id}", path.split("?")[0]) or "/"


class TreeLoader:
    def __init__(self, files: dict[str, str], shims: dict[str, types.ModuleType]) -> None:
        self._files = files
        self._shims = shims
        self._modules: dict[str, types.ModuleType] = {}
        # Every path looked up, with what was there. None means "no such file".
        self.touched: dict[str, str | None] = {}
        self._builtins = {
            name: value for name, value in vars(builtins).items() if name not in _BLOCKED_BUILTINS
        }
        self._builtins["__import__"] = self._import

    def _locate(self, name: str) -> tuple[str, bool] | None:
        stem = name.replace(".", "/")
        for path, is_package in ((f"{stem}/__init__.py", True), (f"{stem}.py", False)):
            self.touched[path] = self._files.get(path)
            if path in self._files:
                return path, is_package
        return None

    def load(self, name: str) -> types.ModuleType:
        if name in self._modules:
            return self._modules[name]
        parent = name.rpartition(".")[0]
        if parent:
            self.load(parent)
        found = self._locate(name)
        if found is None:
            raise ModuleNotFoundError(f"No module named {name!r} in the replica")
        path, is_package = found
        module = types.ModuleType(name)
        module.__file__ = path
        module.__package__ = name if is_package else parent
        module.__builtins__ = self._builtins
        if is_package:
            module.__path__ = []
        self._modules[name] = module
        try:
            exec(compile(self._files[path], path, "exec"), module.__dict__)
        except BaseException:
            del self._modules[name]
            raise
        if parent:
            setattr(self._modules[parent], name.rpartition(".")[2], module)
        return module

    def _resolve(self, name: str) -> types.ModuleType:
        if name in self._shims:
            return self._shims[name]
        if self._locate(name):
            return self.load(name)
        if name.partition(".")[0] in STDLIB:
            return importlib.import_module(name)
        raise ModuleNotFoundError(f"import of {name!r} is not available in the replica")

    def _import(self, name, globals=None, locals=None, fromlist=(), level=0):
        if level:
            package = globals["__package__"].split(".")
            base = package[: len(package) - (level - 1)]
            name = ".".join(base + ([name] if name else []))
        module = self._resolve(name)
        if not fromlist:
            return self._resolve(name.partition(".")[0])
        for item in fromlist:
            if not hasattr(module, item) and self._locate(f"{name}.{item}"):
                self.load(f"{name}.{item}")
        return module
