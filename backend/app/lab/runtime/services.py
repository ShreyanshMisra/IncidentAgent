"""How to call each replica service, and how its dependencies behave.

A model describes the outside world only: who calls, what they send, and how
the dependencies respond when a condition is active. The behaviour under test
comes from the service's own source.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from shims import sign


@dataclass
class ServiceRequest:
    params: dict = field(default_factory=dict)
    headers: dict = field(default_factory=dict)
    body: bytes = b""
    db: object = None


@dataclass
class Event:
    type: str
    delivery_id: int
    partner_id: int


class Model:
    entry = "src.app"

    def __init__(self, world) -> None:
        self.world = world

    def call(self, module, req):
        return module.handle(self.request(req))

    def request(self, req) -> ServiceRequest:
        raise NotImplementedError

    def upstream(self, url: str, req, method: str) -> tuple[float, int, dict]:
        raise ValueError(f"unexpected outbound call to {url}")


class Checkout(Model):
    """Orders are authorized by a payments gateway that sometimes stalls."""

    def request(self, req):
        return ServiceRequest(params={"order_id": req.id})

    def upstream(self, url, req, method):
        p = self.world.params
        latency = 0.24 + 0.12 * req.fate("latency")
        if self.world.active("gateway_stalls") and req.fate("stall") < p["stall_share"]:
            latency = p["stall_seconds"]
        return latency, 200, {"auth_id": f"auth_{req.id}"}


class Webhooks(Model):
    """Partners sign deliveries; some still use the previous secret."""

    def request(self, req):
        p = self.world.params
        old = req.fate("partner") < p["partners_on_previous_secret"]
        secret = p["env"]["WEBHOOK_SECRET_PREVIOUS" if old else "WEBHOOK_SECRET_CURRENT"]
        body = f'{{"delivery": {req.id}}}'.encode()
        self.world.kernel.sleep(0.11 + 0.012 * req.fate("latency"))
        return ServiceRequest(
            params={"event": Event("payment.settled", req.id, req.id % 40)},
            headers={"x-signature": sign(body, secret)},
            body=body,
        )


class Shipping(Model):
    """Rates come from a third-party carrier API, cached for ten minutes."""

    def request(self, req):
        return ServiceRequest(
            params={"postcode": f"{int(req.fate('zone') * 90000) + 10000}", "weight_kg": 1 + req.id % 9}
        )

    def upstream(self, url, req, method):
        p = self.world.params
        if self.world.active("carrier_outage") and req.fate("carrier") < p["carrier_failure_share"]:
            if req.fate("carrier_mode") < 0.5:
                return 60.0, 200, {}
            return 0.9, 503, {}
        return 0.15 + 0.09 * req.fate("latency"), 200, {"amount_usd": 9.5}


class Storefront(Model):
    """Pages render on a fixed number of pods, one core each."""

    def request(self, req):
        return ServiceRequest(params={"user": req.id})


class BrokenCheckout(Model):
    """A Flask app. A share of carts contain a line whose quantity is zero."""

    entry = "app"

    def call(self, module, req):
        self.world.kernel.sleep(0.07 + 0.03 * req.fate("latency"))
        return module.app.routes["/checkout"]()

    def request(self, req):  # pragma: no cover - unused, the route reads flask.request
        raise NotImplementedError

    def prepare(self, req) -> None:
        zero = req.fate("cart") < self.world.params["zero_quantity_share"]
        items = [{"sku": "widget", "qty": 1 + req.id % 3}]
        if zero:
            items.append({"sku": "gadget", "qty": 0})
        req.params["json"] = {"items": items}


MODELS = {
    "checkout-service": Checkout,
    "payments-webhooks": Webhooks,
    "shipping-quotes": Shipping,
    "storefront-api": Storefront,
    "broken-checkout": BrokenCheckout,
}
