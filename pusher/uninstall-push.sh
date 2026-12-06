#!/bin/bash
# Remove the push, two halves:
#   on the machine, as root:   sudo ./uninstall-push.sh --machine
#     stops and removes mm-push.{service,timer}, mm-pushd.service, /etc/machine-monitor-push.env, /usr/local/lib/machine-monitor,
#     /run/machine-monitor (the collector then runs at 10 s),
#     the key /root/.ssh/mm_push_ed25519{,.pub}. The hub's pinned host key stays in /root/.ssh/known_hosts (harmless).
#   on your PC (from any folder):   pusher/uninstall-push.sh --hub <machine>
#     removes that machine's line from the hub user's authorized_keys (after a backup) and its state files. The hub comes
#     from raven.toml ($RAVEN_CONFIG, else the repo root). It leaves mm-in.py, the bin/ and state/ folders and the
#     .bak-mm-push-* backups on the hub; remove those by hand only when no machine pushes any more. For the hub itself
#     (no key line) it only removes its state files.
# The collector is not touched (see the README's "Updating and rolling back" for its removal).
set -euo pipefail
case "${1:-}" in
  --machine)
    [ "$(id -u)" = 0 ] || { echo "run as root"; exit 2; }
    systemctl disable --now mm-push.timer mm-pushd.service 2>/dev/null || true
    rm -f -- /etc/systemd/system/mm-push.service /etc/systemd/system/mm-push.timer /etc/systemd/system/mm-pushd.service \
             /etc/machine-monitor-push.env /usr/local/lib/machine-monitor/mm-push.sh /usr/local/lib/machine-monitor/mm-pushd.py \
             /run/machine-monitor/interval /root/.ssh/mm_push_ed25519 /root/.ssh/mm_push_ed25519.pub
    rmdir /usr/local/lib/machine-monitor /run/machine-monitor 2>/dev/null || true
    systemctl daemon-reload
    echo "push removed from this machine" ;;
  --hub)
    M="${2:?machine}"
    ROOT="$(dirname "$0")/.."
    vars=$(python3 "$ROOT/ravenconf.py" shell "${RAVEN_CONFIG:-$ROOT/raven.toml}") || exit 2
    eval "$vars"
    case " $RAVEN_MACHINES " in *" $M "*) ;; *) echo "REFUSE unknown machine '$M' (raven.toml has: $RAVEN_MACHINES)"; exit 2 ;; esac
    ssh "$RAVEN_HUB_SSH" "bash -s -- $(printf '%q ' "$M" "$RAVEN_HUB_DIR")" <<'EOF'
set -euo pipefail
M=$1; DIR=$2; ak=~/.ssh/authorized_keys
if grep -qE " mm-push ${M}\$" "$ak"; then
  bak="$ak.bak-mm-push-$(date +%Y%m%d%H%M%S%N)"; cp -p "$ak" "$bak"
  t=$(mktemp ~/.ssh/.ak-XXXXXX); grep -vE " mm-push ${M}\$" "$ak" > "$t" || true
  chmod 600 "$t" && mv -f "$t" "$ak"; echo "removed $M from authorized_keys (backup $bak)"
else echo "no line for $M"; fi
rm -f -- "$DIR/state/$M.json" "$DIR/state/$M.now.json" "/run/machine-monitor-page/$M.now.json"
EOF
    ;;
  *) echo "usage: $0 --machine | --hub <machine>"; exit 2 ;;
esac
