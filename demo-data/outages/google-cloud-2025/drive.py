"""One large region: policy-check tasks that all read the same database when they start."""
import json
import random
import sys
from importlib.resources import files
from types import SimpleNamespace

from code_under_test import service_control, startup
from kernel import Kernel, Resource

MINUTE = 60
START, END = -15 * MINUTE, 180 * MINUTE  # 10:30 to 13:45 PDT; the bad policy lands at 10:45
RED_BUTTON = 40 * MINUTE  # "Within 40 minutes of the incident, the red-button rollout was completed"
READS_AT_ONCE, READ_SECONDS, READ_TIMEOUT = 8, 1.0, 10.0


def play(on, params):
    kernel, luck = Kernel(), random.Random(7)
    kernel.now = START
    rows = json.loads(files("code_under_test").joinpath("policies.json").read_text())
    bad = [r for r in rows if r["quota"] is None or r["quota"].get("limit") is None]
    database, up, crash = Resource(kernel, READS_AT_ONCE), set(), {}
    request = SimpleNamespace(project=(bad or rows)[0]["project"], cost=1)

    def visible():
        """Policies as replicated: the new row arrives at 10:45, the red button removes its effect."""
        live = 0 <= kernel.now < RED_BUTTON
        return rows if live else [r for r in rows if r not in bad]

    def read_policies():
        """The database still does the work for a reader that has stopped waiting."""
        asked = kernel.now
        database.acquire(None)
        kernel.sleep(READ_SECONDS)
        database.release()
        return kernel.now - asked <= READ_TIMEOUT

    def serve(n):
        """Answer requests until one crashes the process."""
        up.add(n)
        while True:
            kernel.sleep(luck.uniform(0.2, 1.0))
            try:
                service_control.allowed(request, service_control.load_policies(visible()))
            except Exception as exc:
                crash.setdefault("first", f"{type(exc).__name__}: {exc}")
                up.discard(n)
                return
            # Nothing can change for this task until the policies do.
            change = next(t for t in (0, RED_BUTTON, 10 * END) if t > kernel.now)
            kernel.sleep(change - kernel.now + luck.uniform(0, 10))

    def task(n):
        while True:
            serve(n)
            attempt = 0
            while True:  # it can't serve again until it has read the policies
                attempt += 1
                kernel.sleep(startup.restart_delay(attempt, luck))
                if read_with_timeout(kernel.now):
                    break

    def read_with_timeout(asked):
        from greenlet import getcurrent
        me, state = getcurrent(), {"done": False}

        def reader():
            ok = read_policies()
            if not state["done"]:
                state["done"] = True
                me.switch(ok)

        def give_up():
            if not state["done"]:
                state["done"] = True
                me.switch(False)

        kernel.spawn(kernel.now, reader)
        kernel.at(asked + READ_TIMEOUT, give_up)
        return kernel.park()

    for n in range(params["tasks"]):
        kernel.spawn(START, task, n)
    series = []

    def watch():
        while True:
            kernel.sleep(MINUTE)
            series.append([kernel.now, round(100 * (1 - len(up) / params["tasks"]), 1)])

    kernel.spawn(START, watch)
    kernel.run(END)
    after = [v for t, v in series if t > 0]
    back = next((t for t, v in series if t > RED_BUTTON and v < 5), None)
    down = [t for t, v in series if v >= 50]
    return {
        "failed_pct": round(sum(after) / len(after), 1), "series": [p for i, p in enumerate(series) if i % 3 == 0],
        "facts": {
            "dormant": [not any(v for t, v in series if t < 0 and t > START + 2 * MINUTE),
                        "The new code runs without trouble until the policy arrives"],
            "crash": [bool(crash), f"Every task crashes with {crash['first']}" if crash else "Nothing crashes"],
            "fast": [bool(down) and down[0] <= 2 * MINUTE,
                     f"Half the tasks are down within {down[0] / 60:.0f} min" if down else "Most tasks stay up"],
            "herd": [back is None and bool(down), "It stays down after the red button until someone steps in" if back is None
                     else "It never goes down" if not down else f"It recovers {back / 60:.0f} min after the start"],
        },
    }


job = json.load(sys.stdin)
print(json.dumps(play(job["on"], job["params"])))
