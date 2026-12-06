#!/bin/bash
# Install the push on one machine (run there as root, from a copy of the repo, or of this folder with ravenconf.py and
# raven.toml beside it):
#   sudo ./install-push.sh <machine> <path of live.json> [--start-stream]
# The hub's address, user, folder and host key come from raven.toml ($RAVEN_CONFIG, else beside this script or one folder up).
# Creates the root-only key if missing, pins the hub's host key (and refuses if a pinned key does not match), installs
# mm-push.{sh,service,timer} (one push every 10 s) and mm-pushd.{py,service} (one open connection, live-now.json
# at the interval set on the page, the interval handed to the collector in /run/machine-monitor/interval), and prints the
# public key for authorize-on-hub.sh. It starts nothing unless asked: start the timer once the hub accepts the key
# (systemctl enable --now mm-push.timer), or switch to the stream with --start-stream (needs the stream version of mm-in.py
# on the hub), which disables the timer but keeps it installed. A stream service that is already running is restarted on the
# new code. Rollback of the stream: systemctl disable --now mm-pushd.service && systemctl enable --now mm-push.timer.
# Full removal: uninstall-push.sh.
set -euo pipefail
MACHINE="${1:?machine}"; LIVE="${2:?live.json path}"; MODE="${3:-}"
case "$MODE" in ""|--start-stream) ;; *) echo "REFUSE unknown option '$MODE'"; exit 2 ;; esac
[[ "$LIVE" =~ ^(/[A-Za-z0-9._-]+)+\.json$ && "/$LIVE/" != *"/../"* && "/$LIVE/" != *"/./"* ]] || { echo "REFUSE live.json path '$LIVE'"; exit 2; }
HERE="$(cd "$(dirname "$0")" && pwd)"
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 2; }
CONF="${RAVEN_CONFIG:-}"; LIB=""
for d in "$HERE" "$HERE/.."; do
  [ -z "$CONF" ] && [ -f "$d/raven.toml" ] && CONF="$d/raven.toml"
  [ -z "$LIB" ] && [ -f "$d/ravenconf.py" ] && LIB="$d/ravenconf.py"
done
[ -n "$CONF" ] && [ -n "$LIB" ] || { echo "REFUSE raven.toml or ravenconf.py not found beside this script or one folder up"; exit 2; }
vars=$(python3 "$LIB" shell "$CONF") || exit 2
eval "$vars"
HUB="$RAVEN_HUB_ADDRESS"; HUB_FP="$RAVEN_HUB_HOST_KEY"
case " $RAVEN_MACHINES " in *" $MACHINE "*) ;; *) echo "REFUSE unknown machine '$MACHINE' (raven.toml has: $RAVEN_MACHINES)"; exit 2 ;; esac

# what this replaces is kept in /var/lib/machine-monitor-push/prev-<time>/ (code, env file, units); restore by copying back
PREV="/var/lib/machine-monitor-push/prev-$(date +%Y%m%d%H%M%S)"
install -d -m 700 "$PREV"
for f in /usr/local/lib/machine-monitor/mm-push.sh /usr/local/lib/machine-monitor/mm-pushd.py /etc/machine-monitor-push.env \
         /etc/systemd/system/mm-push.service /etc/systemd/system/mm-push.timer /etc/systemd/system/mm-pushd.service; do
  if [ -f "$f" ]; then cp -p -- "$f" "$PREV/"; fi
done
echo "previous pusher files kept in $PREV"
install -d -m 755 /usr/local/lib/machine-monitor
install -m 755 "$HERE/mm-push.sh" "$HERE/mm-pushd.py" /usr/local/lib/machine-monitor/
local_flag=0; [ -n "$RAVEN_HUB_MACHINE" ] && [ "$MACHINE" = "$RAVEN_HUB_MACHINE" ] && local_flag=1
printf 'MM_LIVE=%s\nMM_LIVE_NOW=%s\nMM_LOCAL=%s\nMM_INTERVAL_FILE=/run/machine-monitor/interval\nMM_MACHINE=%s\nMM_HUB=%s\nMM_HUB_USER=%s\nMM_HUB_BIN=%s\n' \
  "$LIVE" "$(dirname "$LIVE")/live-now.json" "$local_flag" "$MACHINE" "$RAVEN_HUB_USER@$HUB" "$RAVEN_HUB_USER" "$RAVEN_HUB_DIR/bin" \
  > /etc/machine-monitor-push.env
install -m 644 "$HERE/mm-push.service" "$HERE/mm-push.timer" "$HERE/mm-pushd.service" /etc/systemd/system/
systemctl daemon-reload

if [ "$local_flag" = 0 ]; then
  install -d -m 700 /root/.ssh
  [ -f /root/.ssh/mm_push_ed25519 ] || ssh-keygen -q -t ed25519 -N "" -C "mm-push $MACHINE" -f /root/.ssh/mm_push_ed25519
  touch /root/.ssh/known_hosts && chmod 600 /root/.ssh/known_hosts
  pinned=$(ssh-keygen -F "$HUB" -f /root/.ssh/known_hosts 2>/dev/null | grep -v '^#' | awk '$2 == "ssh-ed25519"' || true)
  if [ -n "$pinned" ]; then
    got=$(printf '%s\n' "$pinned" | ssh-keygen -lf - 2>/dev/null | awk '{print $2}' | sort -u)
    [ "$got" = "$HUB_FP" ] || { echo "REFUSE pinned hub ED25519 key(s) '$got' are not only $HUB_FP; remove the wrong line with: ssh-keygen -R $HUB -f /root/.ssh/known_hosts"; exit 1; }
    echo "hub host key already pinned ($got)"
  else
    scan=$(mktemp)
    ssh-keyscan -t ed25519 -T 5 "$HUB" 2>/dev/null > "$scan" || true
    got=$(ssh-keygen -lf "$scan" 2>/dev/null | awk '{print $2}' || true)
    if [ "$got" != "$HUB_FP" ]; then
      echo "REFUSE hub host key '${got:-none: the hub did not answer}' is not $HUB_FP"; rm -f -- "$scan"; exit 1
    fi
    cat "$scan" >> /root/.ssh/known_hosts && rm -f -- "$scan"
    echo "pinned hub host key $got"
  fi
  echo "PUBKEY $(cat /root/.ssh/mm_push_ed25519.pub)"
fi
if [ "$MODE" = --start-stream ]; then
  systemctl disable --now mm-push.timer
  systemctl enable mm-pushd.service && systemctl restart mm-pushd.service
  echo "installed for $MACHINE (live file $LIVE); stream started, mm-push.timer disabled (kept for rollback)"
elif systemctl is-active --quiet mm-pushd.service; then
  systemctl restart mm-pushd.service
  echo "installed for $MACHINE (live file $LIVE); stream restarted on the new code"
else
  echo "installed for $MACHINE (live file $LIVE); nothing started"
fi
