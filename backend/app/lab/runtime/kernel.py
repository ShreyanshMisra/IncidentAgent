"""Virtual-time kernel: thousands of concurrent requests, no waiting, no threads.

Service code is ordinary blocking Python. Each request runs in a greenlet, and
anything that would block (a DB checkout, an HTTP call, sleep) parks it and
hands control to the event loop, which jumps the clock to the next event. The
same inputs always produce the same schedule, so a run is reproducible.
"""
from __future__ import annotations

import heapq
from collections import deque
from itertools import count

from greenlet import getcurrent, greenlet


class Kernel:
    def __init__(self) -> None:
        self.now = 0.0
        self._queue: list = []
        self._seq = count()
        self._hub = getcurrent()

    def at(self, when: float, fn, *args) -> None:
        heapq.heappush(self._queue, (when, next(self._seq), fn, args))

    def spawn(self, when: float, fn, *args) -> None:
        self.at(when, self._start, fn, args)

    def _start(self, fn, args) -> None:
        greenlet(fn, parent=self._hub).switch(*args)

    def park(self):
        """Suspend the current request until something switches back to it."""
        return self._hub.switch()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self.at(self.now + seconds, getcurrent().switch)
            self.park()

    def run(self, until: float) -> None:
        queue = self._queue
        while queue and queue[0][0] <= until:
            when, _, fn, args = heapq.heappop(queue)
            self.now = when
            fn(*args)
        self.now = until


class Resource:
    """A counted resource with a FIFO queue: DB connections, CPU cores."""

    def __init__(self, kernel: Kernel, capacity: int) -> None:
        self.kernel = kernel
        self.capacity = capacity
        self.in_use = 0
        self._waiting: deque = deque()

    def acquire(self, timeout: float | None) -> bool:
        """Take a slot, waiting up to `timeout` seconds. False if it ran out."""
        if self.in_use < self.capacity:
            self.in_use += 1
            return True
        waiter = {"g": getcurrent(), "live": True}
        self._waiting.append(waiter)
        if timeout is not None:
            self.kernel.at(self.kernel.now + timeout, self._expire, waiter)
        return self.kernel.park()

    def _expire(self, waiter: dict) -> None:
        if waiter["live"]:
            waiter["live"] = False
            waiter["g"].switch(False)

    def release(self) -> None:
        while self._waiting:
            waiter = self._waiting.popleft()
            if waiter["live"]:
                waiter["live"] = False  # the slot passes straight to this waiter
                self.kernel.at(self.kernel.now, waiter["g"].switch, True)
                return
        self.in_use -= 1
