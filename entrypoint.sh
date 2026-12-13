#!/bin/sh
# Runs as PUID:PGID when set (Unraid: 99:100), otherwise as root like earlier versions.
set -e
umask "${UMASK:-022}"
if [ -n "$PUID" ] && [ "$(id -u)" = 0 ]; then
  owner="$PUID:${PGID:-$PUID}"
  chown -R "$owner" /config
  exec su-exec "$owner" python3 /app/audiofix.py "$@"
fi
exec python3 /app/audiofix.py "$@"
