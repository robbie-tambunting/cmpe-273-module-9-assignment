"""Checkout Service (port 5001).

Processes an order by calling the Payment Service. The request ID is
forwarded in the X-Request-ID header so both services log the same ID.
If Payment is slower than CHECKOUT_TIMEOUT, Checkout logs the failure and
returns 504 while staying up.
"""

import os
import time

import requests
from flask import Flask, g, jsonify, request

from common.obs import REQUEST_ID_HEADER, init_observability

SERVICE = "checkout"
PORT = int(os.environ.get("CHECKOUT_PORT", "5001"))
PAYMENT_URL = os.environ.get("PAYMENT_URL", "http://127.0.0.1:5002")
TIMEOUT_SECONDS = float(os.environ.get("CHECKOUT_TIMEOUT", "2"))

app = Flask(__name__)
init_observability(app, SERVICE)


def _fail(status: int, message: str, error: str, payment_ms: float):
    g.error = error
    g.log_extra["payment_latency_ms"] = payment_ms
    return (
        jsonify(
            {
                "status": "failed",
                "error": message,
                "request_id": g.request_id,
            }
        ),
        status,
    )


@app.post("/checkout")
def checkout():
    order = request.get_json(silent=True) or {}
    g.log_extra["order_id"] = order.get("order_id")

    started = time.perf_counter()
    try:
        resp = requests.post(
            f"{PAYMENT_URL}/pay",
            json=order,
            headers={REQUEST_ID_HEADER: g.request_id},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.Timeout:
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        return _fail(
            504,
            "payment service timed out",
            f"timeout calling payment after {TIMEOUT_SECONDS}s",
            elapsed,
        )
    except requests.RequestException as exc:
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        return _fail(
            502,
            "payment service unreachable",
            f"payment request failed: {type(exc).__name__}",
            elapsed,
        )

    elapsed = round((time.perf_counter() - started) * 1000, 2)
    if resp.status_code != 200:
        return _fail(
            502,
            "payment service returned an error",
            f"payment returned HTTP {resp.status_code}",
            elapsed,
        )

    g.log_extra["payment_latency_ms"] = elapsed
    return jsonify(
        {
            "status": "confirmed",
            "order_id": order.get("order_id"),
            "payment": resp.json(),
            "request_id": g.request_id,
        }
    )


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=PORT, threaded=True)
