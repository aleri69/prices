#!/usr/bin/env bash
set -euo pipefail
mkdir -p build/ci-logs
for f in health.json restore-result.json validation-result.json publish-result.json; do
    if [[ -f build/$f ]]; then cp "build/$f" build/ci-logs/; fi
done
python scripts/ci/delivery.py report
