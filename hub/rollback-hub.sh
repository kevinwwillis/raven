#!/bin/bash
# Put the hub back to the version hub/install-hub.sh kept in <dir>/prev-<time>, as root:
#   sudo raven-rollback-hub <dir>/prev-<time>     (install-hub.sh installs this file as /usr/local/sbin/raven-rollback-hub)
# Restores raven.toml, ravenconf.py, bin/mm-in.py, site/ and the page's unit and tmpfiles entry (each only if it was kept;
# a first install kept nothing to go back to), then restarts the page. The version being replaced is kept in
# <dir>/rolled-back-<time>/ in the same layout. state/ is never touched.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 2; }
P="${1:?the prev-<time> folder}"
[[ "$P" =~ ^(/[A-Za-z0-9._-]+)+/prev-[0-9]{14}$ ]] && [ -d "$P" ] && [ ! -L "$P" ] || { echo "REFUSE '$P' is not a prev-<time> folder"; exit 2; }
DIR="$(dirname "$P")"
U="$(stat -c %U "$DIR")"
# install-hub.sh keeps prev-<time> root-only (700): its unit and tmpfiles files go into /etc
ME="$(id -un)"   # root
[ "$(stat -c '%U %a' "$P")" = "$ME 700" ] && [ "$(stat -c '%U %a' "$P/etc")" = "$ME 700" ] \
  || { echo "REFUSE $P is not the root-only folder install-hub.sh keeps"; exit 2; }
SYS="${RAVEN_SYSROOT:-}"                  # tests only: a folder standing in for /
UNIT=$SYS/etc/systemd/system/machine-monitor-page.service; TMPF=$SYS/etc/tmpfiles.d/machine-monitor-page.conf
R="$DIR/rolled-back-$(date +%Y%m%d%H%M%S)"
install -d -m 750 -o "$U" -g "$(id -gn "$U")" "$R" "$R/bin" "$R/etc"
for f in raven.toml ravenconf.py bin/mm-in.py; do
  if [ -f "$P/$f" ]; then
    [ -f "$DIR/$f" ] && cp -p -- "$DIR/$f" "$R/$f"
    cp -p -- "$P/$f" "$DIR/$f.restore" && mv -f -- "$DIR/$f.restore" "$DIR/$f"
  fi
done
if [ -d "$P/site" ]; then
  T=$(mktemp -d "$DIR/.site-restore-XXXXXXXX")
  cp -a -- "$P/site" "$T/site"
  if [ -d "$DIR/site" ]; then mv -- "$DIR/site" "$R/site"; fi    # the two moves follow each other directly
  mv -- "$T/site" "$DIR/site"
  rmdir -- "$T"
fi
if [ -f "$P/etc/machine-monitor-page.service" ]; then
  [ -f "$UNIT" ] && cp -p -- "$UNIT" "$R/etc/machine-monitor-page.service"
  install -m 644 "$P/etc/machine-monitor-page.service" "$UNIT"
fi
if [ -f "$P/etc/machine-monitor-page.conf" ]; then
  [ -f "$TMPF" ] && cp -p -- "$TMPF" "$R/etc/machine-monitor-page.conf"
  install -m 644 "$P/etc/machine-monitor-page.conf" "$TMPF"
  systemd-tmpfiles --create "$TMPF"
fi
systemctl daemon-reload
systemctl restart machine-monitor-page.service
echo "rolled back to $P (the replaced version is in $R)"
