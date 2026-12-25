import httpx

from .config import GATEWAY_TIMEOUT_S, GATEWAY_URL


def authorize(order, db_session):
    # Fresh client per call with a hard 2s timeout so a slow gateway can't
    # pin the DB connection this request is holding.
    with httpx.Client(timeout=GATEWAY_TIMEOUT_S) as client:
        resp = client.post(f"{GATEWAY_URL}/authorize", json=order.to_payload())
    resp.raise_for_status()
    db_session.add(order.mark_authorized(resp.json()["auth_id"]))
    return resp.json()
