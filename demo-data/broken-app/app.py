"""broken-checkout — a tiny, intentionally buggy Flask service.

The bug mirrors commit 9f8e7d6 in the demo fixtures: the "express checkout
fast path" skips cart quantity validation, so a line item with qty=0 reaches
the per-line unit-economics calculation and raises ZeroDivisionError. An
unknown SKU similarly raises KeyError. With SENTRY_DSN set, both land in
Sentry as real events with real stack traces.
"""
import os

from flask import Flask, jsonify, request

SENTRY_DSN = os.environ.get("SENTRY_DSN", "")
if SENTRY_DSN:
    import sentry_sdk

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=os.environ.get("SENTRY_ENVIRONMENT", "demo"),
        traces_sample_rate=0.0,
        send_default_pii=False,
    )

app = Flask(__name__)

CATALOG = {
    "widget": 19.99,
    "gadget": 49.50,
    "doodad": 7.25,
}


@app.get("/")
def health():
    return jsonify(
        service="broken-checkout",
        status="ok",
        sentry_enabled=bool(SENTRY_DSN),
    )


@app.post("/checkout")
def checkout():
    payload = request.get_json(force=True)
    items = payload.get("items", [])

    total = 0.0
    lines = []
    for item in items:
        sku = item["sku"]
        qty = item["qty"]
        # NOTE: the express-checkout change (9f8e7d6) removed the qty >= 1
        # validation that used to live here.
        line_total = CATALOG[sku] * qty          # KeyError on unknown SKU
        effective_unit = line_total / qty        # ZeroDivisionError on qty=0
        total += line_total
        lines.append(
            {
                "sku": sku,
                "qty": qty,
                "line_total": round(line_total, 2),
                "effective_unit_price": round(effective_unit, 2),
            }
        )

    return jsonify(order_total=round(total, 2), lines=lines)


if __name__ == "__main__":
    # 5001: port 5000 is claimed by AirPlay on modern macOS.
    app.run(host="127.0.0.1", port=5001, debug=False)
