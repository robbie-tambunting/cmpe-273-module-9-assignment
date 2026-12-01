#!/usr/bin/env bash
# Run the whole demo non-interactively and save text evidence to evidence/.
#
# Backup for your screenshots: keeps the raw terminal output and a copy of
# both services' logs. Start both services first, ideally freshly restarted
# (and with an empty logs/ directory) so the output tells a clean story.
#
#   ./scripts/capture_evidence.sh

set -eu
cd "$(dirname "$0")/.."

OUT="${EVIDENCE_DIR:-evidence}"
mkdir -p "$OUT"

PAUSE=0 ./scripts/demo.sh 2>&1 | tee "$OUT/demo-output.txt"

cp logs/checkout.log "$OUT/checkout.log"
cp logs/payment.log "$OUT/payment.log"
echo
echo "Saved: $OUT/demo-output.txt, $OUT/checkout.log, $OUT/payment.log"
