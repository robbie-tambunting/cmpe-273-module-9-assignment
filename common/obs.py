"""Shared observability for the Checkout and Payment services.

Call ``init_observability(app, "service-name")`` once per Flask app. It adds:

* Request ID propagation (``X-Request-ID`` header, generated if absent).
* One JSON log line per request (stdout + ``logs/<service>.log``).
* In-process metrics exposed at ``GET /metrics``.
* A liveness endpoint at ``GET /health``.

Handlers can enrich the access log line by setting ``g.error`` (a string) or
adding keys to ``g.log_extra`` (a dict).
"""

import json
import logging
import sys
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, g, jsonify, request

REQUEST_ID_HEADER = "X-Request-ID"
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

# Paths that are probes, not business traffic: not logged, not counted.
UNTRACKED_PATHS = {"/metrics", "/health"}

WINDOW_SIZE = 10  # "recent" metrics cover the last N requests
MAX_LATENCY_SAMPLES = 1000  # cap memory for cumulative percentiles


class JsonFormatter(logging.Formatter):
    """Render each log record as a single JSON line."""

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc)
            .isoformat(timespec="milliseconds"),
            "level": record.levelname,
        }
        entry.update(getattr(record, "fields", {}))
        return json.dumps(entry)


def _build_logger(service: str) -> logging.Logger:
    logger = logging.getLogger(f"obs.{service}")
    if logger.handlers:  # already configured (e.g. reloader)
        return logger
    logger.setLevel(logging.INFO)
    logger.propagate = False
    formatter = JsonFormatter()

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    logger.addHandler(stream)

    LOG_DIR.mkdir(exist_ok=True)
    file_handler = logging.FileHandler(LOG_DIR / f"{service}.log")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    return logger


def _percentile(sorted_values: list, pct: float) -> float:
    if not sorted_values:
        return 0.0
    index = min(len(sorted_values) - 1, int(round(pct / 100 * (len(sorted_values) - 1))))
    return sorted_values[index]


class Metrics:
    """Thread-safe request counters, latency stats, and a rolling window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.total = 0
        self.success = 0
        self.failure = 0
        self._latencies = deque(maxlen=MAX_LATENCY_SAMPLES)
        self._window = deque(maxlen=WINDOW_SIZE)  # (ok: bool, latency_ms: float)

    def record(self, ok: bool, latency_ms: float) -> None:
        with self._lock:
            self.total += 1
            if ok:
                self.success += 1
            else:
                self.failure += 1
            self._latencies.append(latency_ms)
            self._window.append((ok, latency_ms))

    def snapshot(self, service: str) -> dict:
        with self._lock:
            latencies = sorted(self._latencies)
            window = list(self._window)
            total, success, failure = self.total, self.success, self.failure

        def rate(failures: int, count: int) -> float:
            return round(failures / count, 3) if count else 0.0

        recent_failures = sum(1 for ok, _ in window if not ok)
        recent_avg = sum(ms for _, ms in window) / len(window) if window else 0.0
        return {
            "service": service,
            "requests_total": total,
            "success_total": success,
            "failure_total": failure,
            "error_rate": rate(failure, total),
            "latency_ms": {
                "avg": round(sum(latencies) / len(latencies), 2) if latencies else 0.0,
                "p50": round(_percentile(latencies, 50), 2),
                "p95": round(_percentile(latencies, 95), 2),
                "max": round(latencies[-1], 2) if latencies else 0.0,
            },
            "recent_window_size": WINDOW_SIZE,
            "recent_requests": len(window),
            "recent_error_rate": rate(recent_failures, len(window)),
            "recent_avg_latency_ms": round(recent_avg, 2),
        }


def init_observability(app: Flask, service: str, untracked=()) -> logging.Logger:
    """Attach request-ID, logging, metrics and probe routes to ``app``.

    ``untracked`` lists extra paths (e.g. admin endpoints) that should not be
    logged or counted in metrics; handlers may log those events themselves.
    """
    logger = _build_logger(service)
    metrics = Metrics()
    skip_paths = UNTRACKED_PATHS | set(untracked)

    @app.before_request
    def _start_request():
        g.request_id = request.headers.get(REQUEST_ID_HEADER) or uuid.uuid4().hex
        g.start_time = time.perf_counter()
        g.error = None
        g.log_extra = {}

    @app.after_request
    def _finish_request(response):
        response.headers[REQUEST_ID_HEADER] = g.request_id
        if request.path in skip_paths:
            return response

        latency_ms = round((time.perf_counter() - g.start_time) * 1000, 2)
        ok = response.status_code < 400
        metrics.record(ok, latency_ms)

        fields = {
            "service": service,
            "request_id": g.request_id,
            "method": request.method,
            "path": request.path,
            "status": response.status_code,
            "latency_ms": latency_ms,
            "outcome": "success" if ok else "failure",
        }
        if g.error:
            fields["error"] = g.error
        fields.update(g.log_extra)

        level = logging.INFO if ok else logging.ERROR
        logger.log(level, "request", extra={"fields": fields})
        return response

    @app.get("/metrics")
    def _metrics():
        return jsonify(metrics.snapshot(service))

    @app.get("/health")
    def _health():
        return jsonify({"service": service, "status": "ok"})

    return logger
