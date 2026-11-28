#!/bin/bash

set -euo pipefail

# Scan
python3 tor-relay-scanner-1.0.4.pyz \
    --torrc \
    --outfile torrc-template-relay-scanner.cfg \
    --ssl \
    --ssl-data-amount 1 \
    -g 1000 \
    --timeout 10.0 \
    --relay-outfile relays \
    --relay-infile relays \
    --relay-infile-fallback

SRC_FILE="torrc-template-relay-scanner.cfg"
DEST_FILE="../../multitor/templates/tor/torrc-template-relay-scanner.cfg"

TMP_FILE="$(mktemp)"

# Build final config
cat > "$TMP_FILE" <<'EOF'
RunAsDaemon 1
# CookieAuthentication 0
SocksBindAddress 127.0.0.1
# NewCircuitPeriod 15
# MaxCircuitDirtiness 15
# NumEntryGuards 8
# CircuitBuildTimeout 5
# ExitRelay 0
# RefuseUnknownExits 0
ClientOnly 1
# StrictNodes 1
# AllowSingleHopCircuits 1
# KeepalivePeriod 60

EOF

# Append generated relay scanner config
cat "$SRC_FILE" >> "$TMP_FILE"

# Append static config block
cat "$(dirname "$0")/../tor-path.conf" >> "$TMP_FILE"

# Ensure destination directory exists
mkdir -p "$(dirname "$DEST_FILE")"

# Replace destination file
mv -f "$TMP_FILE" "$DEST_FILE"

# Cleanup source file
rm -f "$SRC_FILE"

echo "Updated and moved file to: $DEST_FILE"