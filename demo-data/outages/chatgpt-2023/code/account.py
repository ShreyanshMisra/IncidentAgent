"""Looks up cached user records. Written from OpenAI's description, not their code."""
import json


async def profile(cache, user_id):
    record = json.loads(await cache.get(f"user:{user_id}"))
    return record


async def count_visit(cache, user_id):
    return 1 + await cache.incr(f"visits:{user_id}")
