#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

inspect='{{.Id}} {{.State.Status}} {{.State.StartedAt}} {{index .Config.Labels "io.github.nullroute-lab.multitor.reload"}} {{.HostConfig.RestartPolicy.Name}}'
initial=$(docker inspect --type container --format "$inspect" multitor2)
read -r id status _ <<< "$initial"
if [[ $status != running ]]; then
    echo "Skipping scan because multitor2 is $status."
    exit 0
fi

bash update_templates.sh
bash utils/tor-relay-scanner/start.sh

# Pin this run to the original container and boot. A signal cannot start a stopped container.
current=$(docker inspect --type container --format "$inspect" multitor2)
if [[ $current != "$initial" ]]; then
    echo "Container state changed during the scan. Templates are ready for the next start."
elif [[ $current == *" hup always" || $current == *" hup unless-stopped" ]]; then
    docker kill --signal HUP "$id" >/dev/null
    echo "Requested reload of the running MultiTor instance."
else
    echo "Templates are ready for the next start of this MultiTor image."
fi
