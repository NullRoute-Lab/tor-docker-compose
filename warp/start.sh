#!/bin/sh
set -eu
umask 077
exec /app/warp-plus -4 --bind 0.0.0.0:8086 --cache-dir /config
