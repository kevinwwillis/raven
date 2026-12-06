#!/bin/bash
# Run on your PC (from any folder): let one machine's push key run the hub's receiver.
#   pusher/authorize-on-hub.sh <machine> <machine's IPv4 address as the hub sees it> '<public key line>'
# The hub's details and the machine names come from raven.toml ($RAVEN_CONFIG, else raven.toml in the repo root).
# The receiver and the config must already be on the hub (hub/deploy-hub.sh installs them; this script installs no
# files). It puts exactly one line for that machine in the hub user's authorized_keys (after a backup),
# replacing an older line for the same machine (key rotation):
#   restrict,command="<hub dir>/bin/mm-in.py <machine>",from="<address>" ssh-ed25519 <key> mm-push <machine>
# Every input is checked against a strict pattern before it goes anywhere near the file or a remote shell.
# Rollback: pusher/uninstall-push.sh --hub <machine> (removes that line), or restore the backup it names.
set -euo pipefail
M="${1:?machine}"; SRC="${2:?address}"; KEY="${3:?public key}"
ROOT="$(dirname "$0")/.."
CONF="${RAVEN_CONFIG:-$ROOT/raven.toml}"
vars=$(python3 "$ROOT/ravenconf.py" shell "$CONF") || exit 2
eval "$vars"
DIR="$RAVEN_HUB_DIR"; HUB="$RAVEN_HUB_SSH"
case " $RAVEN_MACHINES " in *" $M "*) ;; *) echo "REFUSE unknown machine '$M' (raven.toml has: $RAVEN_MACHINES)"; exit 2 ;; esac
[ "$M" != "$RAVEN_HUB_MACHINE" ] || { echo "REFUSE $M is the hub itself: it pushes without a key"; exit 2; }
[[ "$SRC" =~ ^(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])){3}$ ]] || { echo "REFUSE address '$SRC'"; exit 2; }
[[ "$KEY" =~ ^ssh-ed25519\ [A-Za-z0-9+/]{68}\ mm-push\ ([a-z0-9-]+)$ && "${BASH_REMATCH[1]}" = "$M" ]] \
  || { echo "REFUSE key: must be one ssh-ed25519 key with comment 'mm-push $M'"; exit 2; }
LINE="restrict,command=\"$DIR/bin/mm-in.py $M\",from=\"$SRC\" $KEY"

# The values travel as arguments to a quoted script, never spliced into its text. ssh joins its arguments into one line that
# the hub's shell parses again, so each is quoted for that shell (printf %q) on top of the checks on raven.toml.
ssh "$HUB" "bash -s -- $(printf '%q ' "$M" "$DIR" "$(printf '%s' "$LINE" | base64 -w0)")" <<'EOF'
set -euo pipefail
M=$1; DIR=$2; LINE=$(printf '%s' "$3" | base64 -d)
[ -x "$DIR/bin/mm-in.py" ] && [ -f "$DIR/raven.toml" ] \
  || { echo "REFUSE the hub has no receiver yet: run hub/deploy-hub.sh first"; exit 1; }
case " $(python3 "$DIR/ravenconf.py" shell "$DIR/raven.toml" | sed -n 's/^RAVEN_MACHINES=//p' | tr -d "'") " in
  *" $M "*) ;; *) echo "REFUSE the hub's raven.toml has no machine $M: run hub/deploy-hub.sh first"; exit 1 ;;
esac
ak=~/.ssh/authorized_keys
exec 9>~/.ssh/.mm-push.lock && flock -w 30 9 || { echo "REFUSE another edit holds the lock"; exit 1; }
n=$(grep -cE " mm-push ${M}\$" "$ak" || true)
if [ "$n" = 1 ] && grep -qxF -- "$LINE" "$ak"; then echo "already present for $M"; exit 0; fi
bak="$ak.bak-mm-push-$(date +%Y%m%d%H%M%S%N)"
cp -p "$ak" "$bak"
t=$(mktemp ~/.ssh/.ak-XXXXXX); trap 'rm -f -- "$t"' EXIT
rc=0; grep -vE " mm-push ${M}\$" "$ak" > "$t" || rc=$?
[ "$rc" -le 1 ] || { echo "grep failed ($rc); authorized_keys unchanged"; exit 1; }
[ -s "$t" ] && [ -n "$(tail -c1 "$t")" ] && echo >> "$t"
printf '%s\n' "$LINE" >> "$t"
chmod 600 "$t" && mv -f "$t" "$ak"
echo "authorized $M (backup $bak; $n older line(s) for $M replaced)"
EOF
