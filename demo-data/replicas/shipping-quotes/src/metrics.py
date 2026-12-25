from acme.metrics import Histogram

QUOTE_LATENCY = Histogram(
    "shipping_quote_latency_seconds",
    "Latency of carrier quote lookups",
    labelnames=["region"],
)
