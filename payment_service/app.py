"""Payment Service (port 5002).

Approves payments. A delay can be injected at startup (PAYMENT_DELAY_SECONDS)
or at runtime (POST /admin/delay) to simulate a slow dependency.
"""

import os
import threading
import time

from flask import Flask, g, jsonify, request

from common.obs import init_observability

SERVICE = "payment"
PORT = int(os.environ.get("PAYMENT_PORT", "5002"))

app = Flask(__name__)
logger = init_observability(app, SERVICE, untracked={"/admin/delay"})

_delay_lock = threading.Lock()
_delay_seconds = float(os.environ.get("PAYMENT_DELAY_SECONDS", "0"))


def get_delay() -> float:
    with _delay_lock:
        return _delay_seconds


def set_delay(seconds: float) -> None:
    global _delay_seconds
    with _delay_lock:
        _delay_seconds = seconds


@app.post("/pay")
def pay():
    payload = request.get_json(silent=True) or {}
    delay = get_delay()
    if delay > 0:
        g.log_extra["injected_delay_s"] = delay
        time.sleep(delay)
    return jsonify(
        {
            "status": "approved",
            "order_id": payload.get("order_id"),
            "amount": payload.get("amount"),
            "request_id": g.request_id,
        }
    )


@app.route("/admin/delay", methods=["GET", "POST"])
def admin_delay():
    """Read or set the injected delay. POST {"seconds": 5}; 0 removes it."""
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        try:
            seconds = float(body["seconds"])
            if seconds < 0:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return jsonify({"error": 'body must be {"seconds": <number >= 0>}'}), 400
        previous = get_delay()
        set_delay(seconds)
        logger.warning(
            "delay_changed",
            extra={
                "fields": {
                    "service": SERVICE,
                    "event": "delay_changed",
                    "previous_delay_s": previous,
                    "delay_s": seconds,
                }
            },
        )
    return jsonify({"delay_seconds": get_delay()})


if __name__ == "__main__":
    # threaded so slow /pay calls don't block /metrics or /health
    app.run(host="127.0.0.1", port=PORT, threaded=True)
