#!/bin/sh
# Starts the web UI as the user PUID:PGID (so the files on your share belong to you, not root).
# The web UI itself refuses to start without EMUTRACKER_WEB_PASSWORD (unless
# EMUTRACKER_WEB_AUTH=off) and says why.
set -eu

umask "$UMASK"
if [ "$(id -u)" = 0 ]; then
    mkdir -p /config/web
    chown "$PUID:$PGID" /config /config/web /data 2>/dev/null || true
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups python3 -m emutracker_web "$@"
fi
exec python3 -m emutracker_web "$@"            # already started as a plain user
