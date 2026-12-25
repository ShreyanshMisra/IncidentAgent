from acme import log


def log_delivery(event):
    log.info("webhook.received",
             event_type=event.type,
             delivery_id=event.delivery_id)
