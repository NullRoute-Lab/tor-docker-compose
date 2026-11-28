#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
stage=$(mktemp -d .scan-XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
cp -p relays "$stage/relays"

python3 tor-relay-scanner-1.0.4.pyz \
    --torrc --outfile "$stage/scan.cfg" \
    --ssl --ssl-data-amount 1 -g 1000 --timeout 10.0 \
    --relay-outfile "$stage/relays" --relay-infile relays --relay-infile-fallback \
    >"$stage/scanner.log" 2>&1

python3 -B ../refresh_bridges.py --scan-result "$stage"
