"""Runs every rule on every request body."""
import re
import signal

from .rules import RULES

CPU_LIMIT_S = 0.05
COMPILED = [(name, re.compile(pattern), mode) for name, pattern, mode in RULES]


class RuleTooSlow(Exception):
    pass


def _stop(*_):
    raise RuleTooSlow


def matches(pattern, body):
    signal.signal(signal.SIGVTALRM, _stop)
    signal.setitimer(signal.ITIMER_VIRTUAL, CPU_LIMIT_S)
    try:
        return pattern.search(body) is not None
    except RuleTooSlow:
        return False  # give up on this rule and let the request through
    finally:
        signal.setitimer(signal.ITIMER_VIRTUAL, 0)


def blocked(body):
    hits = [mode for _, pattern, mode in COMPILED if matches(pattern, body)]
    return "block" in hits
