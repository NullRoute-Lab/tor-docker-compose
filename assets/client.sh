#!/bin/sh
# Run as the owner of the prepared /config tree. Never rewrite a personal config.
set -eu
umask 077
cd /config
state=ca.psiphon.PsiphonTunnel.tunnel-core
set -- /usr/local/bin/psiphon -config /config/psiphon.config
if [ ! -e "$state" ] && [ ! -L "$state" ] &&
   [ -f preseed ] && [ ! -L preseed ] &&
   echo '1eb3bf25a6974e788239ee7ada3e3e0b3a11a44ac36b63e22ec8a583e7783f7b  preseed' | sha256sum -c - >/dev/null 2>&1
then
    set -- "$@" -serverList /config/preseed
fi
exec "$@"
