"""Strict unified-diff handling on in-memory source trees.

A hunk applies only where every context and removed line matches, though it may
have drifted: patches here are applied in combinations their authors never saw,
so line numbers shift. Anything that doesn't match raises PatchError.
"""
from __future__ import annotations

import difflib
import hashlib
import re

Tree = dict[str, str]
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_NO_NEWLINE = "\\ No newline at end of file"


class PatchError(ValueError):
    """The diff is malformed or doesn't fit this tree."""


def _path(raw: str) -> str | None:
    raw = raw.split("\t")[0].strip()
    if raw == "/dev/null":
        return None
    path = raw[2:] if raw[:2] in ("a/", "b/") else raw
    if path.startswith("/") or ".." in path.split("/") or "\\" in path:
        raise PatchError(f"unsafe path in diff: {raw!r}")
    return path


def parse(diff: str) -> list[dict]:
    """Split a unified diff into files with their hunks."""
    files: list[dict] = []
    lines = diff.splitlines()
    i = 0
    while i < len(lines):
        if not lines[i].startswith("--- "):
            i += 1
            continue
        if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
            raise PatchError("a '---' line must be followed by '+++'")
        entry = {"old": _path(lines[i][4:]), "new": _path(lines[i + 1][4:]), "hunks": []}
        i += 2
        while i < len(lines) and (m := _HUNK.match(lines[i])):
            want_old = int(m[2]) if m[2] is not None else 1
            want_new = int(m[4]) if m[4] is not None else 1
            i += 1
            body: list[tuple[str, str]] = []
            while want_old > 0 or want_new > 0:
                if i >= len(lines):
                    raise PatchError("diff ends in the middle of a hunk")
                line = lines[i]
                if line == _NO_NEWLINE:
                    i += 1
                    continue
                tag, text = (line[0], line[1:]) if line else (" ", "")
                if tag not in " +-":
                    raise PatchError(f"unexpected line in hunk: {line[:60]!r}")
                want_old -= tag in " -"
                want_new -= tag in " +"
                body.append((tag, text))
                i += 1
            if want_old or want_new:
                raise PatchError("hunk length doesn't match its header")
            entry["hunks"].append({"start": int(m[1]), "body": body})
        if not entry["hunks"]:
            raise PatchError(f"no hunks for {entry['new'] or entry['old']}")
        files.append(entry)
    if not files:
        raise PatchError("not a unified diff: expected the output of `git diff`")
    return files


def _find(lines: list[str], block: list[str], near: int) -> int:
    """Index where `block` occurs, closest to where the hunk said it would be."""
    if not block:
        return min(near, len(lines))
    spots = [i for i in range(len(lines) - len(block) + 1) if lines[i : i + len(block)] == block]
    if not spots:
        raise PatchError("context doesn't match")
    return min(spots, key=lambda i: abs(i - near))


def apply(tree: Tree, diff: str) -> Tree:
    """Return a new tree with the diff applied."""
    out = dict(tree)
    for entry in parse(diff):
        old, new = entry["old"], entry["new"]
        if old is None:
            if new in out:
                raise PatchError(f"{new} already exists")
            lines: list[str] = []
        elif old not in out:
            raise PatchError(f"{old} doesn't exist")
        else:
            lines = out[old].splitlines()
        drift = 0
        for hunk in entry["hunks"]:
            before = [t for tag, t in hunk["body"] if tag in " -"]
            after = [t for tag, t in hunk["body"] if tag in " +"]
            try:
                at = _find(lines, before, max(hunk["start"] - 1, 0) + drift)
            except PatchError as exc:
                raise PatchError(f"{old or new}: {exc} near line {hunk['start']}") from None
            lines[at : at + len(before)] = after
            drift += len(after) - len(before)
        if old is not None and old != new:
            del out[old]
        if new is not None:
            out[new] = "\n".join(lines) + ("\n" if lines else "")
    return out


def edit(tree: Tree, edits: list[dict]) -> Tree:
    """Apply exact-match replacements ({path, old, new}), each matching once."""
    out = dict(tree)
    for e in edits:
        path, old, new = e["path"], e["old"], e["new"]
        if path not in out:
            raise PatchError(f"{path} doesn't exist")
        if not old or out[path].count(old) != 1:
            raise PatchError(f"{path}: the text to replace must occur exactly once")
        out[path] = out[path].replace(old, new)
    return out


def diff_trees(before: Tree, after: Tree) -> str:
    """Unified diff between two trees, in git's format."""
    parts = []
    for path in sorted(before.keys() | after.keys()):
        a, b = before.get(path), after.get(path)
        if a == b:
            continue
        parts.append(f"diff --git a/{path} b/{path}\n")
        if a is None:
            parts.append("new file mode 100644\n")
        if b is None:
            parts.append("deleted file mode 100644\n")
        parts.extend(difflib.unified_diff(
            (a or "").splitlines(keepends=True), (b or "").splitlines(keepends=True),
            f"a/{path}" if a is not None else "/dev/null",
            f"b/{path}" if b is not None else "/dev/null",
        ))
    return "".join(parts)


def tree_hash(tree: Tree) -> str:
    h = hashlib.sha256()
    for path in sorted(tree):
        h.update(f"{path}\0{len(tree[path])}\0{tree[path]}".encode())
    return h.hexdigest()


def reverse(diff: str) -> str:
    """The diff that undoes this one."""
    out: list[str] = []
    for entry in parse(diff):
        old, new = entry["old"], entry["new"]
        out.append(f"--- {f'a/{new}' if new else '/dev/null'}")
        out.append(f"+++ {f'b/{old}' if old else '/dev/null'}")
        for hunk in entry["hunks"]:
            flipped = [({"+": "-", "-": "+"}.get(tag, tag), text) for tag, text in hunk["body"]]
            before = sum(tag in " -" for tag, _ in flipped)
            after = sum(tag in " +" for tag, _ in flipped)
            out.append(f"@@ -{hunk['start']},{before} +{hunk['start']},{after} @@")
            out.extend(tag + text for tag, text in flipped)
    return "\n".join(out) + "\n"


def apply_reverse(tree: Tree, diff: str) -> Tree:
    return apply(tree, reverse(diff))
