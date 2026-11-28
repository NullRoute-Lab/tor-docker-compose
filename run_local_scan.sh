#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

inspect='{{.Id}} {{.State.Status}} {{.State.StartedAt}} '
inspect+='{{if or (eq .HostConfig.PidMode "") (eq .HostConfig.PidMode "private")}}private{{else}}shared{{end}} '
inspect+='{{index .Config.Labels "io.github.nullroute-lab.multitor.reload"}} {{.HostConfig.RestartPolicy.Name}}'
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
elif [[ $current == *" private hup always" || $current == *" private hup unless-stopped" ]]; then
    # Docker's kill API marks the stop as manual. Signal PID 1 from its own namespace
    # so the restart policy applies, while exec itself still requires a running container.
    if docker exec --user 0 "$id" sh -c 'kill -HUP 1'; then
        echo "Requested reload of the running MultiTor instance."
    elif [[ $(docker inspect --type container --format "$inspect" multitor2) != "$initial" ]]; then
        echo "Container state changed before reload."
    else
        exit 1
    fi
else
    echo "Templates are ready for the next start of this MultiTor image."
fi
