#!/bin/sh
# Never runs as root unless PUID=0 asks for it. 99:100 is nobody:users, the owner of shares on Unraid.
set -e
umask "${UMASK:-022}"
if [ "$(id -u)" = 0 ] && [ "${PUID:=99}" != 0 ]; then
  owner="$PUID:${PGID:-100}"
  chown -Rh "$owner" /config  # -h: change links themselves, never what they point to
  exec su-exec "$owner" python3 /app/audiofix.py "$@"
fi
exec python3 /app/audiofix.py "$@"
