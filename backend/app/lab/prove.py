"""Find which commits break a command in any git repository, including pairs.

    uv run python -m app.lab.prove --good v1.4 --bad HEAD --repo ../shop -- pytest -q tests/test_cart.py

`git bisect` finds the one commit where a test starts to fail. It can't tell you
that the failure needs an older commit too, or only appears under a certain
setting. This rebuilds the code from subsets of the commits (delta debugging:
Zeller, 1999) until it has a set where removing any one member stops the failure.

Add --with NAME=VALUE for an environment variable to treat as a suspect. The
command runs in a temporary worktree, so your checkout isn't touched. It runs
the repository's own code, so only point it at code you trust.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

PASS, FAIL, UNKNOWN = "pass", "fail", "unknown"
SKIP_EXIT = 125  # the code git bisect uses for "can't test this one"


class ProveError(Exception):
    """The question can't be answered as asked."""


def minimize(factors: Sequence[str], test: Callable[[frozenset[str]], str]) -> list[str]:
    """Shrink a failing set until no single factor can be removed (ddmin)."""
    current, parts = list(factors), 2
    while len(current) > 1:
        size = -(-len(current) // parts)
        chunks = [current[i:i + size] for i in range(0, len(current), size)]
        for chunk in chunks:
            if test(frozenset(chunk)) == FAIL:
                current, parts = chunk, 2
                break
            rest = [f for f in current if f not in chunk]
            if len(chunks) > 2 and test(frozenset(rest)) == FAIL:
                current, parts = rest, max(parts - 1, 2)
                break
        else:
            if parts >= len(current):
                break
            parts = min(len(current), parts * 2)
    return current


class Repo:
    """Builds any subset of the commits between two refs, in a throwaway worktree."""

    def __init__(
        self, path: str, good: str, bad: str, command: list[str], settings: dict[str, str],
        repeat: int = 1, timeout: float = 600, log: Callable[[str], None] = lambda line: None,
    ) -> None:
        self.path, self.command, self.settings = path, command, settings
        self.repeat, self.timeout, self.log = repeat, timeout, log
        self.base = self._git(path, "rev-parse", "--verify", f"{good}^{{commit}}")
        listed = self._git(path, "log", "--reverse", "--no-merges", "--format=%H%x09%s", f"{good}..{bad}")
        rows = [line.split("\t", 1) for line in listed.splitlines()]
        self.subjects = {sha[:9]: subject for sha, subject in rows}
        self.commits = [sha[:9] for sha, _ in rows]
        self.results: dict[frozenset[str], str] = {}

    @staticmethod
    def _git(cwd: str, *args: str) -> str:
        done = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd,
                              capture_output=True, text=True)
        if done.returncode:
            raise ProveError(done.stderr.strip() or f"git {args[0]} failed")
        return done.stdout.strip()

    def __enter__(self) -> Repo:
        self._tmp = tempfile.TemporaryDirectory(prefix="prove-")
        self.tree = str(Path(self._tmp.name) / "tree")
        self._git(self.path, "worktree", "add", "--detach", self.tree, self.base)
        return self

    def __exit__(self, *exc) -> None:
        try:
            self._git(self.path, "worktree", "remove", "--force", self.tree)
        finally:
            self._tmp.cleanup()

    def test(self, on: frozenset[str]) -> str:
        if on not in self.results:
            self.results[on] = self._run(on)
            names = ", ".join(f for f in [*self.commits, *self.settings] if f in on) or "none of them"
            self.log(f"{self.results[on]:8}{names}")
        return self.results[on]

    def _run(self, on: frozenset[str]) -> str:
        self._git(self.tree, "reset", "--hard", "--quiet", self.base)
        self._git(self.tree, "clean", "-fdq")
        commits = [c for c in self.commits if c in on]
        if commits:
            try:
                self._git(self.tree, "cherry-pick", "--no-commit", *commits)
            except ProveError:
                return UNKNOWN  # this subset doesn't fit together as code
        # Cached bytecode is matched by size and second, too coarse for this.
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        for name, value in self.settings.items():
            env.pop(name, None)
            if name in on:
                env[name] = value
        seen = set()
        for _ in range(self.repeat):
            try:
                code = subprocess.run(self.command, cwd=self.tree, env=env, timeout=self.timeout,
                                      stdin=subprocess.DEVNULL, capture_output=True).returncode
            except subprocess.TimeoutExpired:
                code = 1
            except OSError as exc:
                raise ProveError(f"couldn't run the command: {exc}") from exc
            seen.add(UNKNOWN if code == SKIP_EXIT else FAIL if code else PASS)
        return seen.pop() if len(seen) == 1 else UNKNOWN  # disagreeing runs settle nothing


def prove(repo: Repo) -> dict:
    """The smallest failing set, with the evidence for each member."""
    factors = [*repo.commits, *repo.settings]
    if not factors:
        raise ProveError("there are no commits between those two refs")
    if (start := repo.test(frozenset())) != PASS:
        raise ProveError(f"the command must pass at the good ref, but the result was: {start}")
    if (end := repo.test(frozenset(factors))) != FAIL:
        raise ProveError(f"the command must fail with every commit applied, but the result was: {end}")
    cause = minimize(factors, repo.test)
    without = {f: repo.test(frozenset(cause) - {f}) for f in cause}
    return {
        "cause": cause, "without": without, "confirmed": all(r == PASS for r in without.values()),
        # Another route to the same failure: it survives removing the whole cause.
        "other_cause": repo.test(frozenset(factors) - set(cause)) == FAIL,
        "runs": len(repo.results), "suspects": len(factors),
    }


def report(repo: Repo, result: dict) -> str:
    cause = result["cause"]
    lines = ["", "The failure needs all of these:" if len(cause) > 1 else "The failure needs only this:"]
    for f in cause:
        what = repo.subjects.get(f) or f"set to {repo.settings[f]}"
        lines.append(f"  {f}  {what}")
    lines.append("")
    if result["confirmed"]:
        out = "Take out any one and" if len(cause) > 1 else "Without it"
        lines.append(f"{out} the command passes.")
    else:
        unsure = ", ".join(f for f, r in result["without"].items() if r != PASS)
        lines.append(f"Not confirmed: the code couldn't be tested without {unsure}.")
    if result["other_cause"]:
        lines.append("The rest of the commits also fail without these, so there is a second cause.")
    lines.append(f"{result['suspects']} suspects, {result['runs']} combinations tested.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prove", description=__doc__.split("\n\n")[0])
    parser.add_argument("--good", required=True, help="a ref where the command passes")
    parser.add_argument("--bad", default="HEAD", help="a ref where it fails (default: HEAD)")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--with", dest="settings", action="append", default=[], metavar="NAME=VALUE",
                        help="an environment variable to treat as a suspect (repeatable)")
    parser.add_argument("--repeat", type=int, default=1, help="run each combination this many times")
    parser.add_argument("--timeout", type=float, default=600, help="seconds before a run counts as failing")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- the command to run")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give a command after --")
    if any("=" not in s for s in args.settings):
        parser.error("--with takes NAME=VALUE")
    try:
        with Repo(args.repo, args.good, args.bad, command, dict(s.split("=", 1) for s in args.settings),
                  max(1, args.repeat), args.timeout, log=lambda line: print(line, flush=True)) as repo:
            result = prove(repo)
            print(report(repo, result))
    except ProveError as exc:
        print(f"prove: {exc}", file=sys.stderr)
        return 2
    return 0 if result["confirmed"] else 1


if __name__ == "__main__":
    sys.exit(main())
