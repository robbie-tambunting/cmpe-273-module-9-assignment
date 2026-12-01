#!/usr/bin/env bash
# Demo: success -> injected Payment delay (timeout failures) -> recovery.
#
# Prerequisite: both services running (see README), ideally freshly started so
# the cumulative metrics begin at zero.
#
#   ./scripts/demo.sh            # pauses between stages so you can screenshot
#   PAUSE=0 ./scripts/demo.sh    # runs straight through (used by capture_evidence.sh)
#
# Stage banners are numbered to match the screenshot checklist in the README.

set -u
cd "$(dirname "$0")/.."

CHECKOUT="${CHECKOUT_URL:-http://127.0.0.1:5001}"
PAYMENT="${PAYMENT_URL:-http://127.0.0.1:5002}"
PAUSE="${PAUSE:-1}"
FAIL_REQUESTS="${FAIL_REQUESTS:-5}"
RECOVERY_REQUESTS="${RECOVERY_REQUESTS:-12}"  # > metrics window (10) so recent_error_rate returns to 0
DELAY_SECONDS="${DELAY_SECONDS:-5}"           # must exceed CHECKOUT_TIMEOUT (default 2s)
RUN="$(date +%H%M%S)"
JSON='Content-Type: application/json'

banner() { printf '\n==================== %s ====================\n' "$*"; }
step()   { printf '\n$ %s\n' "$*"; }
pause()  {
  if [ "$PAUSE" = "1" ]; then
    read -r -p $'\n[screenshot now if needed] Press Enter to continue... ' _
  fi
}
pretty() { python3 -m json.tool; }
metrics() {
  step "curl -s $1/metrics"
  curl -s "$1/metrics" | pretty
}
set_delay() {
  step "curl -s -X POST $PAYMENT/admin/delay -d '{\"seconds\": $1}'"
  curl -s -X POST "$PAYMENT/admin/delay" -H "$JSON" -d "{\"seconds\": $1}" | pretty
}
checkout() {  # checkout <request-id> <order-id>  (one-line summary)
  curl -s -o /dev/null -X POST "$CHECKOUT/checkout" -H "$JSON" -H "X-Request-ID: $1" \
    -d "{\"order_id\": \"$2\", \"amount\": 25}" \
    -w "$1 -> HTTP %{http_code} in %{time_total}s\n"
}
trace() {  # trace <request-id>: every log line for this ID, across both services
  # match the quoted value so "demo-fail-1" doesn't also match "demo-fail-1-2"
  step "grep -h '\"request_id\": \"$1\"' logs/checkout.log logs/payment.log"
  grep -h "\"request_id\": \"$1\"" logs/checkout.log logs/payment.log
}

# ---------------------------------------------------------------- preflight
banner "0. PREFLIGHT"
for url in "$CHECKOUT" "$PAYMENT"; do
  step "curl -s $url/health"
  if ! curl -sf "$url/health"; then
    echo "  -> $url is not responding. Start both services first (see README)." >&2
    exit 1
  fi
  echo
done
curl -s -X POST "$PAYMENT/admin/delay" -H "$JSON" -d '{"seconds": 0}' > /dev/null
pause

# ------------------------------------------------------------ 1. success
banner "1. SUCCESSFUL REQUEST (Checkout -> Payment)"
OK_ID="demo-success-$RUN"
step "curl -s -i -X POST $CHECKOUT/checkout -H 'X-Request-ID: $OK_ID' -d '{\"order_id\":\"A1\",\"amount\":25}'"
curl -s -i -X POST "$CHECKOUT/checkout" -H "$JSON" -H "X-Request-ID: $OK_ID" \
  -d '{"order_id":"A1","amount":25}'
echo
pause
trace "$OK_ID"
pause
banner "1b. BASELINE METRICS"
metrics "$CHECKOUT"
metrics "$PAYMENT"
pause

# ------------------------------------------------------- 2. inject delay
banner "2. INJECT PAYMENT DELAY (${DELAY_SECONDS}s > Checkout timeout)"
set_delay "$DELAY_SECONDS"
step "tail -n 1 logs/payment.log"
tail -n 1 logs/payment.log
pause

# ----------------------------------------------------- 3. timeout failure
banner "3. TIMEOUT FAILURES ($FAIL_REQUESTS requests)"
FAIL_ID="demo-fail-$RUN"
step "curl -s -i -X POST $CHECKOUT/checkout -H 'X-Request-ID: $FAIL_ID' ..."
curl -s -i -X POST "$CHECKOUT/checkout" -H "$JSON" -H "X-Request-ID: $FAIL_ID" \
  -d '{"order_id":"A2","amount":25}' -w '\n(time_total=%{time_total}s)\n'
echo
for i in $(seq 2 "$FAIL_REQUESTS"); do
  checkout "demo-fail-$RUN-$i" "A2-$i"
done
pause
banner "3b. SERVICES STILL RUNNING + FAILURE LOGS"
step "curl -s $CHECKOUT/health; curl -s $PAYMENT/health"
curl -s "$CHECKOUT/health"; curl -s "$PAYMENT/health"
step "grep -h '\"level\": \"ERROR\"' logs/checkout.log | tail -n 3"
grep -h '"level": "ERROR"' logs/checkout.log | tail -n 3
pause
banner "3c. TRACE ONE FAILED REQUEST ACROSS BOTH SERVICES"
echo "(waiting for Payment to finish the slow request so its log line appears)"
sleep $((DELAY_SECONDS - 1))
trace "$FAIL_ID"
pause
banner "3d. METRICS DURING FAILURE"
metrics "$CHECKOUT"
pause

# ----------------------------------------------------------- 4. recovery
banner "4. RECOVERY: REMOVE DELAY"
sleep 2  # let Payment finish any in-flight slow requests
set_delay 0
pause
banner "4b. REQUESTS SUCCEED AGAIN ($RECOVERY_REQUESTS requests)"
for i in $(seq 1 "$RECOVERY_REQUESTS"); do
  checkout "demo-recover-$RUN-$i" "B-$i"
done
pause
banner "4c. METRICS AFTER RECOVERY"
metrics "$CHECKOUT"
step "grep -h demo-recover-$RUN logs/checkout.log | tail -n 2"
grep -h "demo-recover-$RUN" logs/checkout.log | tail -n 2

banner "DONE"
