"""From "which combinations failed" to verdicts.

`value` maps a set of active factors to an effect size (for an incident, the
error rate in percentage points). Nothing here knows about services or git, so
the replay lab and the `prove` CLI share it.

Verdicts come from necessity tests, never from the Shapley share. When two
things only fail together, Shapley splits the effect between them, and whichever
does slightly more damage alone gets the larger share. That is a fair way to
divide an effect and a bad way to assign a cause.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from itertools import combinations
from math import factorial

World = frozenset[str]
Value = Callable[[World], float]


def all_worlds(factors: Iterable[str]) -> list[World]:
    """Every combination: nothing first, then singles, pairs, ... everything."""
    items = list(factors)
    return [frozenset(c) for size in range(len(items) + 1) for c in combinations(items, size)]


def shapley(factors: list[str], value: Value) -> dict[str, float]:
    """Each factor's average effect over every order of adding them.

    The shares sum to value(all) - value(none).
    """
    n = len(factors)
    shares = dict.fromkeys(factors, 0.0)
    for f in factors:
        others = [x for x in factors if x != f]
        for world in all_worlds(others):
            weight = factorial(len(world)) * factorial(n - len(world) - 1) / factorial(n)
            shares[f] += weight * (value(world | {f}) - value(world))
    return shares


def necessary(factors: list[str], value: Value, threshold: float) -> list[str]:
    """Factors whose removal alone stops the failure."""
    everything = frozenset(factors)
    if value(everything) < threshold:
        return []
    return [f for f in factors if value(everything - {f}) < threshold]


def minimal_failing_sets(factors: list[str], value: Value, threshold: float) -> list[World]:
    """The smallest combinations that fail with nothing else switched on."""
    found: list[World] = []
    for world in all_worlds(factors):
        if not any(m <= world for m in found) and value(world) >= threshold:
            found.append(world)
    return found


def largest_effect(factor: str, factors: list[str], value: Value) -> float:
    """The most this factor ever changed the outcome, in any combination."""
    others = [x for x in factors if x != factor]
    return max((abs(value(w | {factor}) - value(w)) for w in all_worlds(others)), default=0.0)
