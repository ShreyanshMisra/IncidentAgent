"""The real redis-py cluster client, talking over real sockets to a small Redis server."""
import asyncio
import json
import random
import sys

from code_under_test import account
from redis.asyncio.cluster import RedisCluster

REQUESTS, AT_ONCE = 4000, 40


class Server:
    """Just enough of the Redis protocol for the cluster client: one node with every slot."""

    def __init__(self) -> None:
        self.visits: dict[bytes, int] = {}

    async def start(self) -> int:
        server = await asyncio.start_server(self.talk, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        return self.port

    async def talk(self, reader, writer) -> None:
        luck = random.Random(1)
        try:
            while line := await reader.readline():
                parts = []
                for _ in range(int(line[1:])):
                    size = int((await reader.readline())[1:])
                    parts.append((await reader.readexactly(size + 2))[:-2])
                command = parts[0].upper()
                if command in (b"GET", b"INCRBY"):
                    await asyncio.sleep(luck.uniform(0.0005, 0.002))
                writer.write(self.answer(command, parts))
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    def answer(self, command: bytes, parts: list[bytes]) -> bytes:
        if command == b"CLUSTER":
            return b"*1\r\n*3\r\n:0\r\n:16383\r\n*3\r\n$9\r\n127.0.0.1\r\n:%d\r\n$2\r\nn1\r\n" % self.port
        if command == b"INFO":
            return b"$17\r\ncluster_enabled:1\r\n"
        if command == b"COMMAND":
            rows = [(b"get", b"readonly"), (b"incrby", b"write")]
            return b"*%d\r\n" % len(rows) + b"".join(
                b"*6\r\n$%d\r\n%s\r\n:2\r\n*1\r\n+%s\r\n:1\r\n:1\r\n:1\r\n" % (len(n), n, f) for n, f in rows)
        if command == b"GET":
            body = json.dumps({"user": parts[1].decode().split(":")[1]}).encode()
            return b"$%d\r\n%s\r\n" % (len(body), body)
        if command == b"INCRBY":
            self.visits[parts[1]] = self.visits.get(parts[1], 0) + 1
            return b":%d\r\n" % self.visits[parts[1]]
        return b"+OK\r\n"


async def play(on, params):
    luck, tally = random.Random(4), {"ok": 0, "error": 0, "wrong user": 0, "cancelled": 0}
    port = await Server().start()
    cache = RedisCluster(host="127.0.0.1", port=port)
    await cache.initialize()
    gate, first_error = asyncio.Semaphore(AT_ONCE), []
    hang_up = params["cancel_share"] if "cancellations" in on else 0

    async def request(i):
        async with gate:
            user = str(luck.randrange(1000))
            work = account.profile(cache, user) if i % 4 else account.count_visit(cache, user)
            task = asyncio.ensure_future(work)
            if luck.random() < hang_up:  # the caller goes away while Redis is still answering
                await asyncio.sleep(0.0003)
                task.cancel()
            try:
                result = await task
            except asyncio.CancelledError:
                tally["cancelled"] += 1
            except Exception as exc:
                tally["error"] += 1
                first_error.append(f"{type(exc).__name__}: {exc}"[:110])
            else:
                tally["wrong user" if i % 4 and result["user"] != user else "ok"] += 1

    await asyncio.gather(*(request(i) for i in range(REQUESTS)))
    answered = REQUESTS - tally["cancelled"]
    failed, wrong = tally["error"] + tally["wrong user"], tally["wrong user"]
    return {
        "failed_pct": round(100 * failed / answered, 1), "series": [],
        "facts": {
            "wrong-user": [wrong > 0, f"{100 * wrong / answered:.0f}% of answers hold another user's record"],
            "errors": [tally["error"] > wrong, f"{100 * tally['error'] / answered:.0f}% of requests end in an error"
                       + (f", such as {first_error[0]}" if first_error else "")],
        },
    }


job = json.load(sys.stdin)
print(json.dumps(asyncio.run(play(job["on"], job["params"]))))
