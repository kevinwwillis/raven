#!/bin/bash
# Run on your PC, from the repo root: copy what the hub needs to a fresh folder on the hub and run hub/install-hub.sh there
# with sudo (the hub user needs sudo rights), then remove that folder.
#   hub/deploy-hub.sh [--restart-receivers]
# The hub's ssh destination comes from raven.toml ($RAVEN_CONFIG, else raven.toml in the repo root).
set -euo pipefail
OPT="${1:-}"
case "$OPT" in ""|--restart-receivers) ;; *) echo "REFUSE unknown option '$OPT'"; exit 2 ;; esac
CONF="$(realpath -e -- "${RAVEN_CONFIG:-$(dirname "$0")/../raven.toml}")"   # resolved before the cd, so a relative path works
cd "$(dirname "$0")/.."
vars=$(python3 ravenconf.py shell "$CONF") || exit 2
eval "$vars"
L=$(mktemp -d); trap 'rm -rf -- "${L:?}"' EXIT
cp -- "$CONF" "$L/raven.toml"
tar -cf - ravenconf.py receiver/mm-in.py site/server.py site/migrate_layout.py site/static site/machine-monitor-page.service.in \
    site/machine-monitor-page.tmpfiles.in hub/install-hub.sh hub/rollback-hub.sh -C "$L" raven.toml \
  | ssh -- "$RAVEN_HUB_SSH" "set -e; D=\$(mktemp -d); trap 'rm -rf -- \"\${D:?}\"' EXIT; tar -C \"\$D\" -xf -; sudo \"\$D/hub/install-hub.sh\" $OPT"
