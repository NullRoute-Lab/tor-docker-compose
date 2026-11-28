#!/usr/bin/env bash
set -euo pipefail
exec python3 "$(dirname "$0")/utils/refresh_bridges.py" "$@"
