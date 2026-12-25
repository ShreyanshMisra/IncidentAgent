"""Receives payment events from partners."""
from .webhooks.logging import log_delivery
from .webhooks.verify import verify


def handle(request):
    event = request.params["event"]
    log_delivery(event)
    verify(request.body, request.headers["x-signature"])
    return {"received": event.delivery_id}, 200
