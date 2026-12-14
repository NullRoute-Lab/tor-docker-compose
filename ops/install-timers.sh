#!/bin/bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")/.."
test -f stack.json
[[ "$PWD" == "$HOME/"* && "$PWD" != *" "* ]]
path="%h/${PWD#"$HOME/"}"
dir="$HOME/.config/systemd/user"
mkdir -p "$dir"
for task in bridges weekly bridges-retry weekly-retry; do
    command=daily
    schedule='*-*-* 03:30:00'
    if [[ $task == weekly* ]]; then
        command=weekly
        schedule='Wed *-*-* 04:15:00'
        if [[ $(uname -m) == aarch64 ]]; then schedule='Wed *-*-* 05:15:00'; fi
    fi
    if [[ $task == bridges-retry ]]; then
        schedule='*-*-* 09,15,21:30:00'
        command=daily-retry
    elif [[ $task == weekly-retry ]]; then
        command=weekly-retry
        hour=04
        hours=10,16,22
        if [[ $(uname -m) == aarch64 ]]; then hour=05; hours=11,17,23; fi
        schedule="*-*-* $hours:15:00
OnCalendar=Mon,Tue,Thu,Fri,Sat,Sun *-*-* $hour:15:00"
    fi
    condition=
    if [[ $task == *-retry ]]; then condition="ConditionPathExists=$path/.pending-${command%-retry}"; fi
    cat >"$dir/nr-$task.service" <<UNIT
[Unit]
Description=Validate local proxy $task inputs
After=network-online.target
$condition
[Service]
Type=oneshot
WorkingDirectory=$path
ExecStart=/bin/bash $path/ops/stack $command
TimeoutStartSec=35min
TimeoutStopSec=150s
Nice=10
UMask=0077
NoNewPrivileges=yes
Environment=PATH=/usr/bin:/bin
LogRateLimitIntervalSec=60s
LogRateLimitBurst=80
UNIT
    cat >"$dir/nr-$task.timer" <<UNIT
[Unit]
Description=Run local proxy $task check
[Timer]
OnCalendar=$schedule
RandomizedDelaySec=12min
Persistent=true
[Install]
WantedBy=timers.target
UNIT
done
systemctl --user daemon-reload
systemctl --user enable --now nr-bridges.timer nr-weekly.timer nr-bridges-retry.timer nr-weekly-retry.timer
