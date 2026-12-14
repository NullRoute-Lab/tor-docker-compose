#!/bin/bash
set -eu
umask 077
count=${TOR_INSTANCES:-5}
[[ $count =~ ^[1-9][0-9]?$ ]] || exit 64
# shellcheck disable=SC2329
stop() {
    trap - TERM INT
    multitor --kill --user root >/dev/null 2>&1 || true
    exit 0
}
trap stop TERM INT
multitor --init "$count" --user root --socks-port 9000 --control-port 9900 \
    --proxy "${PROXY_MODE:-custom_lb}" >/tmp/launcher.log 2>&1
read -r pid </run/multitor-ready || [[ -n ${pid:-} ]]
[[ $pid =~ ^[1-9][0-9]*$ ]] || exit 1
echo 'SOCKS listener started, waiting for verified Tor circuits'
while kill -0 "$pid" 2>/dev/null; do
    sleep 10 &
    wait "$!"
done
echo 'Load balancer exited' >&2
exit 1
