#!/bin/sh
# A failed tunnel must never trigger continuous WireGuard attempts.
set -eu
umask 077
child=
# shellcheck disable=SC2329
shutdown() {
    if [ -n "$child" ]; then kill -TERM "$child" 2>/dev/null || true; fi
    exit 0
}
trap shutdown TERM INT
wait_child() {
    child=$!
    wait "$child" || true
    child=
}
delay=300
while :; do
    # Keep a damaged primary intact for recovery. The upstream client otherwise
    # removes it on a parse error. Use a disposable copy for a warm launch.
    cache=/config
    if [ -e /config/primary/wgcf-identity.json ]; then
        cache=$(mktemp -d)
        cp -R /config/primary "$cache/"
    fi
    /app/warp-plus -4 --bind 0.0.0.0:8086 --cache-dir "$cache" "$@" >/dev/null 2>&1 &
    child=$!
    n=0
    while kill -0 "$child" 2>/dev/null && [ "$n" -lt 55 ]; do
        if netstat -lnt | grep -q ':8086 '; then
            echo 'Independent WARP listener ready'
            wait "$child" || true
            break
        fi
        sleep 1
        n=$((n + 1))
    done
    if kill -0 "$child" 2>/dev/null; then
        kill -TERM "$child" 2>/dev/null || true
        sleep 2
        kill -KILL "$child" 2>/dev/null || true
    fi
    wait "$child" 2>/dev/null || true
    child=
    if [ "$cache" != /config ]; then rm -rf "$cache"; fi
    echo "Independent WARP unavailable. Retry in ${delay}s."
    sleep "$delay" &
    wait_child
    delay=1800
done
