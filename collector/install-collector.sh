#!/bin/bash
# Install or update Raven's collector on this machine: run as root from a copy of the repo (pusher/deploy-push.sh
# --with-collector makes one and runs this before install-push.sh).
#   sudo collector/install-collector.sh
# Installs psutil (and pynvml when the machine has NVIDIA GPUs) from apt if missing, then
#   /usr/local/lib/raven/raven-collect.py, ravenconf.py, and raven.toml (mode 600: it holds the privacy words)
#   /etc/systemd/system/raven-collect.service
# checks that one sample can be taken, and (re)starts the service, which writes /var/lib/raven/live.json and live-now.json.
# Each file it replaces is kept in /var/lib/raven-install/prev-<time>/; roll back by copying them back and restarting.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 2; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONF="${RAVEN_CONFIG:-$ROOT/raven.toml}"
PY=/usr/bin/python3
export PYTHONDONTWRITEBYTECODE=1        # root must leave no bytecode in the copy, which the deploying user removes
for f in "$CONF" "$ROOT/ravenconf.py" "$ROOT/collector/raven-collect.py" "$ROOT/collector/raven-collect.service"; do
  [ -f "$f" ] || { echo "REFUSE missing $f"; exit 2; }
done
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "REFUSE $PY must be Python 3.11 or newer"; exit 2; }
"$PY" "$ROOT/ravenconf.py" check "$CONF" >/dev/null
need=()
"$PY" -c 'import psutil' 2>/dev/null || need+=(python3-psutil)
if [ -d /proc/driver/nvidia/gpus ] && ! "$PY" -c 'import pynvml' 2>/dev/null; then need+=(python3-pynvml); fi
if [ ${#need[@]} -gt 0 ]; then
  echo "installing ${need[*]} from apt"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q "${need[@]}" >/dev/null
fi

# one sample from the staged copy, into a folder of this run, before anything is switched
T=$(mktemp -d)
trap 'rm -rf -- "${T:?}"' EXIT
RAVEN_CONFIG="$CONF" RAVEN_LIVE="$T/live.json" RAVEN_INTERVAL_FILE="$T/none" timeout 60 "$PY" "$ROOT/collector/raven-collect.py" --once
"$PY" -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["kind"] == "now" and d["processes"]["ok"], d["processes"]' "$T/live-now.json" \
  || { echo "REFUSE the collector's test sample is incomplete; nothing changed"; exit 1; }

L=/usr/local/lib/raven; UNIT=/etc/systemd/system/raven-collect.service
P="/var/lib/raven-install/prev-$(date +%Y%m%d%H%M%S)"
install -d -m 700 "$P"
for f in "$L/raven-collect.py" "$L/ravenconf.py" "$L/raven.toml" "$UNIT"; do if [ -f "$f" ]; then cp -p -- "$f" "$P/"; fi; done
install -d -m 755 "$L"
install -m 755 "$ROOT/collector/raven-collect.py" "$L/raven-collect.py"
install -m 644 "$ROOT/ravenconf.py" "$L/ravenconf.py"
install -m 600 "$CONF" "$L/raven.toml"
install -m 644 "$ROOT/collector/raven-collect.service" "$UNIT"
systemctl daemon-reload
systemctl enable raven-collect.service >/dev/null 2>&1
systemctl restart raven-collect.service
for _ in $(seq 1 15); do
  if [ -s /var/lib/raven/live-now.json ] && [ "$(( $(date +%s) - $(stat -c %Y /var/lib/raven/live-now.json) ))" -lt 15 ]; then
    echo "collector running: /var/lib/raven/live.json and live-now.json (previous files kept in $P)"; exit 0
  fi
  sleep 1
done
echo "FAILED raven-collect is not writing /var/lib/raven/live-now.json; see: journalctl -u raven-collect -n 30 (previous files in $P)"
exit 1
