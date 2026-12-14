#!/usr/bin/env bash
# Compatibility entry point. No relay sweep or service restart.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
unset DOCKER_CONTEXT
export DOCKER_HOST=unix:///var/run/docker.sock
exec 8>maintenance.lock
flock -w 600 8
inspect='{{.Id}} {{.State.Status}} {{.State.StartedAt}} {{.Image}}'
initial=$(docker inspect --type container --format "$inspect" multitor2)
read -r id status _ image <<< "$initial"
[[ $status == running && ! -e stopped ]] || exit 0
target=multitor/templates/tor
if [[ -d pool/tor ]]; then target=pool/tor; fi
if [[ $target == pool/tor && ${REMOTE_ONLY:-0} != 1 ]]; then touch .pending-selection; fi
failed=0
python3 -B utils/refresh_bridges.py --template-dir "$target" --tor-image "$image" "$@" || failed=$?
[[ $(docker inspect --type container --format "$inspect" multitor2) == "$initial" && ! -e stopped ]] || exit 0
if [[ $target == pool/tor && ${REMOTE_ONLY:-0} != 1 ]]; then
    # The two log directories have size-limited backing. Retain the newest
    # diagnostics and bound old active files without signalling any process.
    docker exec "$id" sh -ec '
        for file in /var/log/tor/notices_*.log /usr/src/app/log/stdout.log; do
            [ -f "$file" ] && [ ! -L "$file" ] || continue
            if [ "$(stat -c %s "$file")" -gt 1048576 ]; then
                [ ! -L "$file.previous" ] || continue
                tail -c 65536 "$file" > "$file.previous"
                : > "$file"
            fi
        done'
    [[ ! -e stopped && $(docker inspect --type container --format "$inspect" multitor2) == "$initial" ]] || exit 0
    python3 -B utils/select_bridges.py "$PWD" "$image" --container "$id"
    rm -f .pending-selection
fi
exit "$failed"
