from acme.cache import TTLCache

from .carrier import live_rate
from .zones import zone_for

recent = TTLCache(ttl_seconds=600)


def quote(postcode, weight_kg):
    key = (postcode, weight_kg)
    amount = recent.get(key)
    if amount is None:
        amount = live_rate(zone_for(postcode), weight_kg)
        recent.set(key, amount)
    return {"amount_usd": amount}, 200
