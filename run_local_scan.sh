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
failed=0
python3 -B utils/refresh_bridges.py --template-dir "$target" --tor-image "$image" "$@" || failed=$?
[[ $(docker inspect --type container --format "$inspect" multitor2) == "$initial" && ! -e stopped ]] || exit 0
if [[ $target == pool/tor && ${REMOTE_ONLY:-0} != 1 ]]; then
    python3 -B utils/select_bridges.py "$PWD" "$image" --container "$id"
fi
exit "$failed"
