# CMPE 273 Module 9: Diagnosing a Distributed Failure with Logs, Metrics, and Request IDs

Two small Flask services, **Checkout** and **Payment**, instrumented with request logs, latency and success/failure metrics, and a request ID that follows each order across both services. The project demonstrates one successful request, a timeout caused by an injected Payment delay, and recovery after the delay is removed.

## Contents

1. [Architecture](#architecture)
2. [Running the services](#running-the-services)
3. [Observability implementation](#observability-implementation)
4. [Demo 1: successful request](#demo-1-successful-request)
5. [Demo 2: timeout failure](#demo-2-timeout-failure)
6. [Following one request across both services](#following-one-request-across-both-services)
7. [Demo 3: recovery](#demo-3-recovery)
8. [Reflection](#reflection)

## Architecture

```
                 X-Request-ID: <id>               X-Request-ID: <id> (forwarded)
  ┌────────┐  POST /checkout   ┌──────────────────┐     POST /pay      ┌─────────────────┐
  │ Client │ ────────────────▶ │ Checkout Service │ ─────────────────▶ │ Payment Service │
  │ (curl) │ ◀──────────────── │      :5001       │ ◀───────────────── │      :5002      │
  └────────┘   200 / 504 / 502 │  timeout = 2s    │    200 approved    │  delay: 0 → 5s  │
                               └────────┬─────────┘                    └────────┬────────┘
                                        │                                       │
                      logs/checkout.log │ GET /metrics        logs/payment.log  │ GET /metrics
                      (JSON, 1 line/req)│ GET /health         (JSON, 1 line/req)│ GET /health
                                        ▼                                       │ POST /admin/delay
                              same request_id in both logs ◀────────────────────┘
```

| Service  | Port | Endpoints | Notes |
|----------|------|-----------|-------|
| Checkout | 5001 | `POST /checkout`, `GET /metrics`, `GET /health` | Calls Payment with a 2s timeout (`CHECKOUT_TIMEOUT`). Returns 200 on success, 504 on timeout, 502 on other Payment failures. |
| Payment  | 5002 | `POST /pay`, `POST /admin/delay`, `GET /metrics`, `GET /health` | `POST /admin/delay {"seconds": N}` injects (or removes, with `0`) a delay at runtime, with no restart. |

## Running the services

Requires Python 3.10+. Run everything from the repository root.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Start each service in its own terminal (activate the venv in each):

```bash
# Terminal 1: Payment Service (port 5002)
rm -f logs/*.log        # optional: start with clean logs, BEFORE starting the services
python -m payment_service.app

# Terminal 2: Checkout Service (port 5001)
python -m checkout_service.app
```

Send an order:

```bash
curl -s -i -X POST http://127.0.0.1:5001/checkout \
  -H 'Content-Type: application/json' \
  -d '{"order_id":"A1","amount":25}'
```

Run the full guided demo (success → inject delay → timeouts → recovery) in a third terminal:

```bash
./scripts/demo.sh                 # pauses between stages so you can take screenshots
PAUSE=0 ./scripts/demo.sh         # runs straight through
./scripts/capture_evidence.sh     # runs non-interactively and saves output to evidence/
```

Inject or remove the Payment delay by hand:

```bash
curl -s -X POST http://127.0.0.1:5002/admin/delay -H 'Content-Type: application/json' -d '{"seconds": 5}'
curl -s -X POST http://127.0.0.1:5002/admin/delay -H 'Content-Type: application/json' -d '{"seconds": 0}'
```

Configuration (environment variables): `CHECKOUT_TIMEOUT` (default `2`), `PAYMENT_URL` (default `http://127.0.0.1:5002`), `PAYMENT_DELAY_SECONDS` (default `0`), `CHECKOUT_PORT`, `PAYMENT_PORT`.

> Start the services only after clearing `logs/`. Deleting a log file while a service is running leaves that service writing to a deleted file.

## Observability implementation

Both services share [`common/obs.py`](common/obs.py), which provides:

- **Request ID (trace ID):** the `X-Request-ID` header. Checkout reuses an incoming ID or generates a UUID, forwards it to Payment, and returns it in the response. Both services stamp it on every log line.
- **Request logs:** one JSON line per request with `ts`, `level`, `service`, `request_id`, `method`, `path`, `status`, `latency_ms`, and `outcome`. Failures also include `error`. Lines go to stdout and to `logs/<service>.log`. Successes log at `INFO` and failures at `ERROR`.
- **Request latency:** measured per request and logged as `latency_ms`. Checkout also logs `payment_latency_ms`, the time spent waiting on Payment.
- **Success/failure counts:** `GET /metrics` returns `requests_total`, `success_total`, `failure_total`, a cumulative `error_rate`, and latency `avg/p50/p95/max`. It also returns `recent_error_rate` and `recent_avg_latency_ms` over the **last 10 requests**, so recovery shows up immediately instead of being diluted by history.
- **Probes:** `/health` and `/metrics` calls are not logged or counted, so they don't skew the numbers.

## Demo 1: successful request

Checkout receives the order, forwards the request ID to Payment, and returns `200 confirmed`. Example (request ID `demo-success-200821`):

```
$ curl -s -i -X POST http://127.0.0.1:5001/checkout -H 'X-Request-ID: demo-success-200821' -d '{"order_id":"A1","amount":25}'
HTTP/1.1 200 OK
X-Request-ID: demo-success-200821

{"order_id":"A1","payment":{"amount":25,"order_id":"A1","request_id":"demo-success-200821","status":"approved"},"request_id":"demo-success-200821","status":"confirmed"}
```

![Successful checkout request](docs/screenshots/02-success-request.png)

The same ID appears in both services' logs, with low latency (Checkout 11.18 ms, Payment 0.14 ms):

```json
{"ts": "2026-12-01T04:08:34.740+00:00", "level": "INFO", "service": "payment", "request_id": "demo-success-200821", "method": "POST", "path": "/pay", "status": 200, "latency_ms": 0.14, "outcome": "success"}
{"ts": "2026-12-01T04:08:34.742+00:00", "level": "INFO", "service": "checkout", "request_id": "demo-success-200821", "method": "POST", "path": "/checkout", "status": 200, "latency_ms": 11.18, "outcome": "success", "order_id": "A1", "payment_latency_ms": 10.79}
```

![Success logs in both services](docs/screenshots/03-success-logs.png)

Baseline metrics before any failure: 0 failures, error rate 0.0 on both services.

![Baseline metrics](docs/screenshots/04-metrics-baseline.png)

Both services running (Checkout on 5001, Payment on 5002):

![Services running](docs/screenshots/01-services-running.png)

## Demo 2: timeout failure

### Injecting the delay

A 5-second delay is injected into Payment, longer than Checkout's 2-second timeout. Payment logs the change as a `delay_changed` event.

![Delay injected](docs/screenshots/05-delay-injected.png)

### Checkout detects the timeout

Five orders were sent. Each one returned **`504 GATEWAY TIMEOUT` after about 2.0 s**, which is Checkout's timeout, not Payment's 5 s delay:

```
{"error":"payment service timed out","request_id":"demo-fail-200821","status":"failed"}
(time_total=2.012411s)
demo-fail-200821-2 -> HTTP 504 in 2.007845s
demo-fail-200821-3 -> HTTP 504 in 2.005163s
demo-fail-200821-4 -> HTTP 504 in 2.003759s
demo-fail-200821-5 -> HTTP 504 in 2.007373s
```

![Timeout response](docs/screenshots/06-timeout-response.png)

### The service stays running and logs the failure

Right after the timeouts, `/health` on both services still returns `ok`, and Checkout wrote an `ERROR` line for each failed request:

![Health checks and ERROR logs](docs/screenshots/07-timeout-logs.png)

### Metrics during the failure

After 1 success and 5 timeouts, Checkout's metrics show the failure rate and latency jump:

| Metric (Checkout) | Baseline | During failure |
|---|---|---|
| `requests_total` | 1 | 6 |
| `failure_total` | 0 | 5 |
| `error_rate` | 0.0 | **0.833** |
| `recent_avg_latency_ms` | 11.18 | **1671.96** |
| `latency_ms.max` / `p95` | 11.18 | **2005.39** |

![Metrics during failure](docs/screenshots/09-metrics-during-failure.png)

## Following one request across both services

The request ID `demo-fail-200821` ties together the two services' separate log files:

```
$ grep -h '"request_id": "demo-fail-200821"' logs/checkout.log logs/payment.log
{"ts": "2026-12-01T04:11:03.574+00:00", "level": "ERROR", "service": "checkout", "request_id": "demo-fail-200821", "method": "POST", "path": "/checkout", "status": 504, "latency_ms": 2005.39, "outcome": "failure", "error": "timeout calling payment after 2.0s", "order_id": "A2", "payment_latency_ms": 2004.34}
{"ts": "2026-12-01T04:11:06.574+00:00", "level": "INFO", "service": "payment", "request_id": "demo-fail-200821", "method": "POST", "path": "/pay", "status": 200, "latency_ms": 5001.39, "outcome": "success", "injected_delay_s": 5.0}
```

![Trace across both services](docs/screenshots/08-trace-grep.png)

Reading the two lines together:

- **Checkout** gave up after **2005 ms** with a 504 and logged `timeout calling payment after 2.0s`.
- **Payment** did not fail. It finished 3 seconds later, at 04:11:06.574, and logged a `200` after **5001 ms** with `injected_delay_s: 5.0`.
- So the failure is not in Checkout or in Payment's logic. Payment is slow, and Checkout's timeout turned that slowness into an error. Neither log alone says that.

## Demo 3: recovery

The delay is removed with `POST /admin/delay {"seconds": 0}` (no restart), and 12 more orders are sent. All 12 return `HTTP 200` in about 2.4 to 6.1 ms, compared with the 2.0 s timeouts before:

![Delay removed and requests succeeding](docs/screenshots/10-11-delay-removed-and-recovery.png)

Checkout's metrics after recovery:

![Metrics after recovery](docs/screenshots/12-metrics-recovered.png)

| Metric (Checkout) | Baseline | During failure | After recovery |
|---|---|---|---|
| `requests_total` | 1 | 6 | 18 |
| `failure_total` | 0 | 5 | 5 (no new failures) |
| `error_rate` (cumulative) | 0.0 | 0.833 | **0.278** (decreasing) |
| `recent_error_rate` (last 10 requests) | 0.0 | 0.833 | **0.0** |
| `recent_avg_latency_ms` | 11.18 | 1671.96 | **1.96** |
| `latency_ms.p50` | 11.18 | 2003.11 | **2.21** |

How to read the recovery numbers:

- `error_rate` is cumulative since startup, so it falls gradually (0.833 → 0.278) as successes accumulate. It never forgets the 5 failures.
- `recent_error_rate` and `recent_avg_latency_ms` cover only the last 10 requests, so they show that the system has recovered right now: 0.0 errors and about 2 ms latency.
- The cumulative `latency_ms.avg` (558.75), `p95` and `max` (about 2005 ms) still include the failure period. That is history, not current behavior. `p50` and the recent window show the current state.

## Reflection

How do logs, traces, and metrics help diagnose failures in a distributed system?

Each of the three measurements tell you something different about a distributed system and allow you to keep track of failures. Logs tell you what happened by providing specific error messages. Metrics tell you that something is wrong by providing measurement values such as error rate or response latency. Traces tell you where the failure happened via a request ID. In our assignment, metrics showed the the Checkout service's error rate rose to 0.833 and latency hit 2000ms. The logs recorded the timeout error in the checkout service for each failed request. Following the request ID across both the payment and checkout services' logs show where it happened.

## Project layout

```
common/obs.py               shared observability (JSON logs, request IDs, metrics)
checkout_service/app.py     Checkout Service (:5001)
payment_service/app.py      Payment Service (:5002)
scripts/demo.sh             guided success → failure → recovery demo
scripts/capture_evidence.sh runs the demo and saves output to evidence/
evidence/                   captured demo output and service logs from the demo run
docs/screenshots/           screenshots referenced in this README
```
