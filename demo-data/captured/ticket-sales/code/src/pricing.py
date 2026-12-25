import os

import httpx

TIMEOUT_S = 1.0
client = httpx.Client(base_url=os.environ["PRICING_URL"], timeout=TIMEOUT_S)

# Tries before giving up on a price.
ATTEMPTS = 1


def live_price(event_id):
    """The current price, or None when pricing can't say. The page still loads without it."""
    for _ in range(ATTEMPTS):
        try:
            response = client.get(f"/prices/{event_id}")
            response.raise_for_status()
            return response.json()["amount"]
        except httpx.HTTPError:
            continue
    return None
