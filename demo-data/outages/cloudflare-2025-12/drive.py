"""Requests through the old proxy, evaluated by a real Lua 5.1 interpreter."""
import json
import random
import sys
from importlib.resources import files

from lupa import lua51

MINUTE = 60
START, END = -10 * MINUTE, 25 * MINUTE  # 08:37 to 09:12 UTC; the switch is thrown at 08:47
AFFECTED = 0.28  # share of traffic on the old proxy with the managed ruleset, from the report


def play(on, params):
    lua, source = lua51.LuaRuntime(), files("code_under_test")
    rulesets = lua.execute(source.joinpath("rulesets.lua").read_text())
    thrown = lua.execute(source.joinpath("killswitch.lua").read_text())
    rules = lua.eval('{{id="block-bad-bots", action="block"}, {id="run-test-rules", action="execute", rules={1, 2}}}')
    luck, series, error = random.Random(7), [], None
    for t in range(START, END, MINUTE):
        failed = 0
        for _ in range(200):
            if luck.random() >= AFFECTED:
                continue
            try:
                rulesets.evaluate(rules, thrown if t >= 0 else lua.table())
            except lua51.LuaError as exc:
                failed += 1
                error = error or str(exc).splitlines()[0].split(": ", 1)[-1]
        series.append([t, failed / 2])
    after = [v for t, v in series if t >= 0]
    published = "attempt to index field 'execute' (a nil value)"
    return {
        "failed_pct": round(sum(after) / len(after), 1), "series": series,
        "facts": {
            "message": [error == published, f"Lua says: {error}" if error else "Lua raises nothing"],
            "share": [0.2 <= sum(after) / len(after) / 100 <= 0.36, f"{sum(after) / len(after):.0f}% of requests fail"],
            "instant": [bool(after[0]), "It fails in the first minute" if after[0] else "Nothing changes"],
        },
    }


job = json.load(sys.stdin)
print(json.dumps(play(job["on"], job["params"])))
