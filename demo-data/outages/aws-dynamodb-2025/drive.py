"""Three enactors, a planner and one regional endpoint, on a virtual clock."""
import json
import random
import sys

from code_under_test import enactor
from kernel import Kernel

MINUTE = 60
START = -30 * MINUTE  # 23:18, half an hour of normal running before the failure at 23:48
END = 157 * MINUTE  # 02:25, when operators restored DNS by hand
ENDPOINTS = ["dynamodb.us-east-1", "fips", "ipv6", *(f"account-{i}" for i in range(9))]
REGIONAL = ENDPOINTS[0]


class Stuck(Exception):
    """The plan an endpoint points at no longer exists, so it can't be replaced."""


class DNS:
    def __init__(self) -> None:
        self.active = dict.fromkeys(ENDPOINTS, 0)

    def replace(self, endpoint, plan, plans) -> None:
        """A transaction: remove the current plan's records and add the new plan's."""
        if self.active[endpoint] not in plans:
            raise Stuck(endpoint)
        if plan not in plans:
            return  # cleaned up while this enactor was waiting, so there's nothing to apply
        self.active[endpoint] = plan

    def resolve(self, endpoint, plans) -> list:
        return plans.get(self.active[endpoint], [])


def play(on, params, seed=1, end=END):
    kernel, luck, dns = Kernel(), random.Random(seed), DNS()
    kernel.now = START
    plans = {0: ["10.0.0.1", "10.0.0.2"]}
    slow = "slow-enactor" in on
    delayed, stuck = {"writes": 0}, []

    def planner():
        for generation in range(1, 10_000):
            kernel.sleep(MINUTE)
            plans[generation] = [f"10.0.{generation % 250}.1", f"10.0.{generation % 250}.2"]

    def run_enactor(n):
        kernel.sleep(luck.uniform(0, MINUTE))
        while True:
            # One enactor picks up a plan and then crawls through its endpoints.
            crawl = slow and n == 0 and not delayed["writes"] and kernel.now >= -params["delay_minutes"] * MINUTE

            def wait_for_turn(endpoint, crawl=crawl):
                if crawl and endpoint == REGIONAL:
                    delayed["writes"] += 1
                    kernel.sleep(params["delay_minutes"] * MINUTE + luck.uniform(0, 30))
                else:
                    kernel.sleep(luck.uniform(1, 3))

            try:
                enactor.apply_latest(plans, dns, ENDPOINTS, wait_for_turn)
            except Stuck as exc:
                stuck.append((kernel.now, n, str(exc)))
            kernel.sleep(luck.uniform(120, 360))

    kernel.spawn(START, planner)
    for n in range(3):
        kernel.spawn(START, run_enactor, n)
    series, empty_at = [], None

    def look_up():
        nonlocal empty_at
        while True:
            empty = not dns.resolve(REGIONAL, plans)
            if empty and empty_at is None:
                empty_at = kernel.now
            series.append([kernel.now, 100.0 if empty else 0.0])
            kernel.sleep(20)

    kernel.spawn(START, look_up)
    kernel.run(end)
    after = [v for t, v in series if t >= 0]
    tried_after = {n for t, n, _ in stuck if empty_at is not None and t > empty_at}
    return {
        "failed_pct": round(sum(after) / len(after), 1), "series": thin(series),
        "facts": {
            "empty": [bool(empty_at is not None), "The regional record ends up empty"],
            "stuck": [len(tried_after) == 3, f"{len(tried_after)} of 3 enactors tried to repair it and couldn't"],
            "old-plan": [bool(empty_at is not None and dns.active[REGIONAL] < max(plans) - enactor.KEEP_GENERATIONS),
                         f"It still points at plan {dns.active[REGIONAL]}. The newest is {max(plans)}"],
        },
    }


def thin(series, step=150):
    """The worst value in each stretch, so a chart can't hide a short failure."""
    out = {}
    for t, v in series:
        out[int(t // step) * step] = max(v, out.get(int(t // step) * step, 0))
    return [[t, v] for t, v in out.items()]


def main():
    job = json.load(sys.stdin)
    if job["params"].get("tries"):  # how often does the timing line up?
        hits = [play(job["on"], job["params"], seed, 5 * MINUTE)["failed_pct"] > 0 for seed in range(job["params"]["tries"])]
        print(json.dumps({"failed_pct": round(100 * sum(hits) / len(hits), 1), "facts": {}, "series": []}))
    else:
        print(json.dumps(play(job["on"], job["params"], job["params"]["seed"])))


main()
