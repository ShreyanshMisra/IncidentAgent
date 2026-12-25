"""Time the WAF on ordinary request bodies, then see what those costs do to a busy server."""
import json
import random
import signal
import sys
import time

from code_under_test import waf
from kernel import Kernel, Resource

MINUTE = 60
START, END = -3 * MINUTE, 6 * MINUTE  # 13:39 to 13:48 UTC; the rule goes live at 13:42
CORES, REQUESTS_PER_SECOND, OTHER_WORK_S, GIVE_UP_S = 4, 60, 0.02, 10.0
CAP_S = 1.0  # stop timing one body after a second of CPU; the real cost is higher


def bodies(luck):
    """What sites receive all day: forms, JSON and prose."""
    out = []
    for size in (200, 400, 800, 1500, 3000):
        rows = [f'{{"id":{luck.randrange(10**6)},"price":{luck.randrange(9999)},"tags":["a","b"]}}' for _ in range(80)]
        out.append(("[" + ",".join(rows))[:size])
        out.append("&".join(f"field{i}={luck.randrange(10**4)}" for i in range(400))[:size])
        out.append(("the quick brown fox jumps over the lazy dog " * 90)[:size])
    return out


class Capped(BaseException):
    pass


def cost(body):
    """(CPU seconds, whether it was cut off, whether it was blocked)."""
    def cap(*_):
        raise Capped

    signal.signal(signal.SIGALRM, cap)
    signal.setitimer(signal.ITIMER_REAL, CAP_S)
    began, blocked, cut = time.process_time(), False, False
    try:
        blocked = waf.blocked(body)
    except Capped:
        cut = True
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    return time.process_time() - began, cut, blocked


def serve(costs):
    """Failure and CPU use, minute by minute, on a server with a fixed number of cores."""
    kernel, luck = Kernel(), random.Random(3)
    kernel.now = START
    cores, rows, busy = Resource(kernel, CORES), [], {}

    def request(t):
        ok = cores.acquire(GIVE_UP_S)
        if ok:
            work = OTHER_WORK_S + (luck.choice(costs) if t >= 0 else 0.0)
            for part in range(int(work / 0.5) + 1):
                minute = int(kernel.now // MINUTE)
                chunk = min(0.5, work - 0.5 * part)
                busy[minute] = busy.get(minute, 0) + chunk
                kernel.sleep(chunk)
            cores.release()
        rows.append((t, ok and kernel.now - t < GIVE_UP_S))

    for i in range((END - START) * REQUESTS_PER_SECOND):
        t = START + (i + luck.random()) / REQUESTS_PER_SECOND
        kernel.spawn(t, request, t)
    kernel.run(END + 2 * GIVE_UP_S)
    series = []
    for m in range(START, END, MINUTE // 2):
        part = [ok for t, ok in rows if m <= t < m + MINUTE // 2]
        series.append([m, round(100 * (1 - sum(part) / len(part)), 1)])
    return series, min(100, round(100 * busy.get(3, 0) / (CORES * MINUTE))), round(100 * busy.get(-2, 0) / (CORES * MINUTE))


def main():
    json.load(sys.stdin)
    sample = bodies(random.Random(5))
    waf.blocked("warm up")
    timed = [cost(b) for b in sample]
    series, cpu, cpu_before = serve([c for c, _, _ in timed])
    after = [v for t, v in series if t >= MINUTE]
    failed = round(sum(after) / len(after), 1)
    worst = max(timed)
    slow = f"over {CAP_S:g}s" if any(cut for _, cut, _ in timed) else f"{1000 * worst[0]:.0f}ms"
    print(json.dumps({
        "failed_pct": failed, "series": series,
        "facts": {
            "cpu": [cpu >= 95, f"CPU goes from {cpu_before}% to {cpu}%"],
            "ordinary": [worst[0] > 0.5, f"The slowest ordinary request body takes {slow} of CPU"],
            "simulate": [not any(b for _, _, b in timed), "The rule blocks nothing, and still has to run"],
            "traffic": [failed >= 50, f"{failed:.0f}% of requests fail"],
        },
    }))


main()
