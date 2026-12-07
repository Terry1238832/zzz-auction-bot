#!/bin/bash
# Sync PHAETHON web console & relay script to k50 (/opt/zzz-site) and reload relay.py.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

cp "$ROOT/scripts/k50_relay.py" "$STAGE/relay.py"
cp "$ROOT/src/app/mobile_console.html" "$STAGE/mobile_console.html"
cp "$ROOT/assets/AppIcon.png" "$STAGE/AppIcon.png"
if [ -d "$ROOT/data/collection_red_refs" ]; then
  mkdir -p "$STAGE/red_refs"
  cp "$ROOT/data/collection_red_refs/"*.png "$STAGE/red_refs/" 2>/dev/null || true
fi

COPYFILE_DISABLE=1 tar --no-xattrs -C "$STAGE" -czf - . | ssh -o ConnectTimeout=15 k50 '
  set -e
  mkdir -p /opt/zzz-site/cache /opt/zzz-site/icons /opt/zzz-site/red_refs
  tar -C /opt/zzz-site -xzf -
  chmod +x /opt/zzz-site/relay.py
  # Restart relay.py; run.sh watchdog immediately respawns it
  if [ -f /opt/zzz-site/run.pid ]; then
    RPID="$(cat /opt/zzz-site/run.pid)"
    pkill -P "$RPID" -f relay.py 2>/dev/null || true
  fi
  for i in $(seq 1 12); do
    if curl -sf http://127.0.0.1:8766/healthz; then echo; exit 0; fi
    sleep 0.6
  done
  exit 1
'
echo "Synced to k50 successfully."
