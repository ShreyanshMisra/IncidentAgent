"""Refuse code changes that reach for the interpreter instead of the service.

First of three layers. The loader then limits imports and builtins, and the
child process denies files, sockets and subprocesses. Together they stop
accidents and casual abuse. They are not a security boundary, which is why
custom code is off in production by default (config.lab_allow_custom_code).
"""
from __future__ import annotations

import ast

from . import patching

MAX_FILE_CHARS = 20_000
_FORBIDDEN_NAMES = frozenset({"getattr", "setattr", "delattr", "type", "object", "super", "dir"})
_FORBIDDEN_ATTRIBUTES = ("gi_", "cr_", "ag_", "f_", "tb_", "co_")


class UnsafeChange(patching.PatchError):
    """The change uses something replica code has no reason to use."""


def screen_edits(edits: list[dict]) -> None:
    if not edits or len(edits) > 20:
        raise UnsafeChange("give between 1 and 20 edits")
    for e in edits:
        if not all(isinstance(e.get(k), str) for k in ("path", "old", "new")):
            raise UnsafeChange("each edit needs a path, old text, and new text")


def screen_tree(before: patching.Tree, after: patching.Tree) -> None:
    """Check every Python file the change touches."""
    for path, text in after.items():
        if before.get(path) == text:
            continue
        if len(text) > MAX_FILE_CHARS:
            raise UnsafeChange(f"{path} is too large")
        if path.endswith(".py"):
            _screen_source(path, text)


def _screen_source(path: str, text: str) -> None:
    try:
        nodes = ast.walk(ast.parse(text))
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise UnsafeChange(f"{path} doesn't parse: {exc}") from None
    for node in nodes:
        bad = None
        if isinstance(node, ast.Attribute):
            if node.attr.startswith(("_", *_FORBIDDEN_ATTRIBUTES)) or node.attr in ("format", "format_map"):
                bad = f".{node.attr}"
        elif isinstance(node, ast.Name) and (node.id in _FORBIDDEN_NAMES or _dunder(node.id)):
            bad = node.id if node.id != "__name__" else None
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if "__" in node.value and node.value != "__main__":
                bad = "a string containing '__'"
        if bad:
            raise UnsafeChange(f"{path}:{node.lineno} uses {bad}, which the replica doesn't allow")


def _dunder(name: str) -> bool:
    return name.startswith("__")
