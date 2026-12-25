import httpx

CARRIER_URL = "https://api.carrier-rates.example"
CARRIER_TIMEOUT_S = 5.0

client = httpx.Client(timeout=CARRIER_TIMEOUT_S)


def live_rate(zone, weight_kg):
    resp = client.get(f"{CARRIER_URL}/rates", params={"zone": zone, "kg": weight_kg})
    resp.raise_for_status()
    return resp.json()["amount_usd"]
