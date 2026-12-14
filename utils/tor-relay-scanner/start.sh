#!/usr/bin/env bash
# Preserve the legacy cache and keep all scheduled invocations passive.
set -euo pipefail
exec bash "$(dirname -- "$0")/../../run_local_scan.sh" "$@"
