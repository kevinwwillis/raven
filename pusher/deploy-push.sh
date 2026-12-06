#!/bin/bash
# Run on your PC, from the repo root: install or update one machine's pusher, code and settings together, through
# pusher/install-push.sh on that machine (the only way pusher code reaches a machine, the hub included).
#   pusher/deploy-push.sh <machine> <ssh destination | --local> <path of live.json on that machine> [--start-stream] [--with-collector]
# --with-collector also installs or updates Raven's collector there first (collector/install-collector.sh); its live.json is
# /var/lib/raven/live.json, which is then the path to give.
# --local installs on this PC itself. The files go over as one tar into a fresh folder there, install-push.sh runs with
# sudo, and the folder is removed. A first install prints the machine's public key: give it to pusher/authorize-on-hub.sh.
set -euo pipefail
M="${1:?machine}"; DEST="${2:?ssh destination or --local}"; LIVE="${3:?live.json path}"; shift 3
MODE=""; COLLECTOR=0
for o in "$@"; do
  case "$o" in --start-stream) MODE=--start-stream ;; --with-collector) COLLECTOR=1 ;; *) echo "REFUSE unknown option '$o'"; exit 2 ;; esac
done
[[ "$M" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]] || { echo "REFUSE machine '$M'"; exit 2; }
[[ "$DEST" = --local || "$DEST" =~ ^[A-Za-z0-9._][A-Za-z0-9._@:-]*$ ]] || { echo "REFUSE ssh destination '$DEST'"; exit 2; }
[[ "$LIVE" =~ ^(/[A-Za-z0-9._-]+)+\.json$ && "/$LIVE/" != *"/../"* && "/$LIVE/" != *"/./"* ]] || { echo "REFUSE live.json path '$LIVE'"; exit 2; }
CONF="$(realpath -e -- "${RAVEN_CONFIG:-$(dirname "$0")/../raven.toml}")"   # resolved before the cd, so a relative path works
cd "$(dirname "$0")/.."
vars=$(python3 ravenconf.py shell "$CONF") || exit 2
eval "$vars"
case " $RAVEN_MACHINES " in *" $M "*) ;; *) echo "REFUSE unknown machine '$M' (raven.toml has: $RAVEN_MACHINES)"; exit 2 ;; esac
L=$(mktemp -d); trap 'rm -rf -- "${L:?}"' EXIT
cp -- "$CONF" "$L/raven.toml"
FILES=(ravenconf.py pusher/install-push.sh pusher/mm-push.sh pusher/mm-pushd.py pusher/mm-push.service pusher/mm-push.timer
       pusher/mm-pushd.service)
FIRST=""
if [ "$COLLECTOR" = 1 ]; then
  FILES+=(collector/raven-collect.py collector/raven-collect.service collector/install-collector.sh)
  FIRST="sudo \"\$D/collector/install-collector.sh\"; "
fi
REMOTE="set -e; D=\$(mktemp -d); trap 'rm -rf -- \"\${D:?}\"' EXIT; tar -C \"\$D\" -xf -; $FIRST sudo \"\$D/pusher/install-push.sh\" $M $LIVE $MODE"
if [ "$DEST" = --local ]; then
  tar -cf - "${FILES[@]}" -C "$L" raven.toml | bash -c "$REMOTE"
else
  tar -cf - "${FILES[@]}" -C "$L" raven.toml | ssh -- "$DEST" "$REMOTE"
fi
