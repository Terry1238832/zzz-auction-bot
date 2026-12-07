#!/bin/bash
# Persistent reverse SSH tunnel: Mac 127.0.0.1:8765 -> k50 127.0.0.1:18765
# Managed by ~/Library/LaunchAgents/com.terry.zzz-k50-tunnel.plist
set -u
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

exec /usr/bin/ssh \
  -N \
  -T \
  -o BatchMode=yes \
  -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=30 \
  -o ServerAliveCountMax=3 \
  -o TCPKeepAlive=yes \
  -o ConnectTimeout=15 \
  -R 127.0.0.1:18765:127.0.0.1:8765 \
  k50
