"""Outbound redelivery of events we failed to process."""
from acme import queue


def schedule_retry(delivery):
    queue.enqueue(delivery, delay=30)
