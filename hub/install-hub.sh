#!/bin/bash
# Install or update Raven's hub side: run on the hub as root, from a copy of the repo (hub/deploy-hub.sh makes one).
#   sudo hub/install-hub.sh [--restart-receivers]
# Everything comes from raven.toml ($RAVEN_CONFIG, else the repo root): the hub user, the install folder and the page port.
# This is the only script that installs files on the hub; pusher/authorize-on-hub.sh only adds machines' keys.
#
# What it installs, in the hub folder <dir> and in /etc:
#   <dir>/raven.toml (mode 640), <dir>/ravenconf.py   the config and its reader
#   <dir>/bin/mm-in.py                                the receiver the machines' push keys run
#   <dir>/site/                                       the page server and the page
#   <dir>/state/                                      readings, settings and layout (created if missing, never touched)
#   /etc/systemd/system/machine-monitor-page.service, /etc/tmpfiles.d/machine-monitor-page.conf   filled from site/*.in
#
# Order: every new file is staged and checked first (the config loads, the templates fill completely, the site is whole);
# only then is anything switched. Each file or folder it replaces is kept in <dir>/prev-<time>/, and if the page does not
# answer after the switch, everything is put back from there and the page restarted on the old version (exit 1).
# Running receivers keep their old code until their ssh session ends; --restart-receivers ends them now (each machine's
# pusher reconnects within seconds).
#
# Roll back by hand: sudo raven-rollback-hub <dir>/prev-<time>  (hub/rollback-hub.sh, installed root-only in /usr/local/sbin)
set -euo pipefail
RESTART_RX=0
case "${1:-}" in "") ;; --restart-receivers) RESTART_RX=1 ;; *) echo "REFUSE unknown option '$1'"; exit 2 ;; esac
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 2; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONF="${RAVEN_CONFIG:-$ROOT/raven.toml}"
PY=/usr/bin/python3                       # the interpreter the unit runs
SYS="${RAVEN_SYSROOT:-}"                  # tests only: a folder standing in for / (for /etc and /usr/local/sbin)
for f in "$CONF" ravenconf.py receiver/mm-in.py site/server.py site/migrate_layout.py site/static/index.html \
         site/machine-monitor-page.service.in site/machine-monitor-page.tmpfiles.in hub/rollback-hub.sh; do
  case "$f" in /*) p="$f" ;; *) p="$ROOT/$f" ;; esac
  [ -f "$p" ] || { echo "REFUSE missing $p"; exit 2; }
done
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "REFUSE $PY must be Python 3.11 or newer (tomllib)"; exit 2; }
vars=$("$PY" "$ROOT/ravenconf.py" shell "$CONF") || exit 2
eval "$vars"
U="$RAVEN_HUB_USER"; DIR="$RAVEN_HUB_DIR"; PORT="$RAVEN_HUB_PAGE_PORT"
[ "$U" != root ] || { echo "REFUSE hub.user must not be root"; exit 2; }
id -u "$U" >/dev/null 2>&1 || { echo "REFUSE hub user '$U' does not exist on this machine"; exit 2; }
G="$(id -gn "$U")"
case "$DIR" in
  /|/bin|/bin/*|/boot|/boot/*|/dev|/dev/*|/etc|/etc/*|/home|/lib|/lib/*|/lib32|/lib32/*|/lib64|/lib64/*|/media|/mnt|/opt|/proc|/proc/*|/root|/root/*|/run|/run/*|/sbin|/sbin/*|/srv|/sys|/sys/*|/tmp|/usr|/usr/*|/var|/var/lib|/var/log|/var/log/*)
    echo "REFUSE hub.dir '$DIR' is a system folder; use a folder of its own such as /srv/raven"; exit 2 ;;
esac
if getent passwd | awk -F: -v d="$DIR" '$6 == d {f=1} END {exit !f}'; then
  echo "REFUSE hub.dir '$DIR' is a user's home folder; use a folder of its own such as $DIR/raven"; exit 2
fi
# an existing folder must already belong to the hub user (made by this script, or by hand for Raven)
for d in "$DIR" "$DIR/bin" "$DIR/state" "$DIR/site"; do
  if [ -L "$d" ]; then echo "REFUSE $d is a symbolic link"; exit 2; fi
  if [ -e "$d" ] && [ "$(stat -c %U "$d")" != "$U" ]; then echo "REFUSE $d exists and is not owned by $U"; exit 2; fi
done
case "$DIR" in /home/*) PROTECT_HOME=read-only ;; *) PROTECT_HOME=true ;; esac
# the port must be free, or held by this page itself (its main process)
command -v ss >/dev/null || { echo "REFUSE ss (iproute2) is needed to check the page port"; exit 2; }
command -v curl >/dev/null || { echo "REFUSE curl is needed to check that the page answers after the install"; exit 2; }
holders=$(ss -ltnpH "sport = :$PORT" | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u || true)
if [ -n "$holders" ]; then
  page_pid=$(systemctl show -p MainPID --value machine-monitor-page.service 2>/dev/null || echo 0)
  [ "$holders" = "$page_pid" ] || { echo "REFUSE port $PORT is already in use by another program (pid $holders); pick another hub.page_port"; exit 2; }
fi
STAMP=$(date +%Y%m%d%H%M%S)

# ---- stage and check: nothing live changes in this part ----
for d in "$DIR" "$DIR/bin" "$DIR/state"; do [ -d "$d" ] || install -d -m 755 -o "$U" -g "$G" "$d"; done
S=$(mktemp -d "$DIR/.stage-XXXXXXXX")       # a fresh, unpredictable name: root never follows a planted link
trap 'rm -rf -- "${S:?}"' EXIT
mkdir -m 750 "$S/bin" "$S/site"
chown "$U:$G" "$S" "$S/bin" "$S/site"
install -m 640 -o "$U" -g "$G" "$CONF" "$S/raven.toml"
install -m 644 -o "$U" -g "$G" "$ROOT/ravenconf.py" "$S/ravenconf.py"
install -m 755 -o "$U" -g "$G" "$ROOT/receiver/mm-in.py" "$S/bin/mm-in.py"
tar -C "$ROOT/site" -cf - server.py migrate_layout.py static | tar -C "$S/site" -xf -
chown -R "$U:$G" "$S/site"
sudo -u "$U" "$PY" "$S/ravenconf.py" check "$S/raven.toml" >/dev/null || { echo "REFUSE the config does not load as $U; nothing changed"; exit 1; }
for f in server.py migrate_layout.py static/index.html static/app.js static/common.js; do
  [ -s "$S/site/$f" ] || { echo "REFUSE staged site lacks $f; nothing changed"; exit 1; }
done
fill() { sed -e '/^#T /d' -e "s|@USER@|$U|g" -e "s|@DIR@|$DIR|g" -e "s|@PORT@|$PORT|g" -e "s|@PROTECT_HOME@|$PROTECT_HOME|g" "$1"; }
fill "$ROOT/site/machine-monitor-page.service.in" > "$S/machine-monitor-page.service"
fill "$ROOT/site/machine-monitor-page.tmpfiles.in" > "$S/machine-monitor-page.conf"
if grep -q '@[A-Z_]*@' "$S/machine-monitor-page.service" "$S/machine-monitor-page.conf"; then
  echo "REFUSE a template placeholder was left unfilled; nothing changed"; exit 1
fi

# ---- keep what is replaced, then switch ----
# kept root-only: the rollback, which runs as root, installs from here into /etc
P="$DIR/prev-$STAMP"
mkdir -m 700 "$P" && mkdir -m 700 "$P/bin" "$P/etc"
UNIT=$SYS/etc/systemd/system/machine-monitor-page.service; TMPF=$SYS/etc/tmpfiles.d/machine-monitor-page.conf
for f in raven.toml ravenconf.py bin/mm-in.py; do if [ -f "$DIR/$f" ]; then cp -p -- "$DIR/$f" "$P/$f"; fi; done
if [ -f "$UNIT" ]; then cp -p -- "$UNIT" "$P/etc/machine-monitor-page.service"; fi
if [ -f "$TMPF" ]; then cp -p -- "$TMPF" "$P/etc/machine-monitor-page.conf"; fi
if [ -d "$DIR/site" ]; then cp -a -- "$DIR/site" "$P/site"; fi
echo "previous version kept in $P"
install -d -m 755 "$SYS/usr/local/sbin"
install -m 755 -o root -g root "$ROOT/hub/rollback-hub.sh" "$SYS/usr/local/sbin/raven-rollback-hub"
FIRST=1; [ -f "$P/raven.toml" ] && FIRST=0
undo() {
  if [ "$FIRST" = 1 ]; then
    echo "FAILED on a first install: there is no earlier version to go back to; the page is left as installed"
  else
    echo "FAILED: putting the previous version back from $P"
    journalctl -u machine-monitor-page -n 20 --no-pager || true
    "$SYS/usr/local/sbin/raven-rollback-hub" "$P" || echo "the rollback failed too: run sudo raven-rollback-hub $P"
  fi
}
trap 'rc=$?; if [ "$rc" != 0 ]; then trap - ERR; undo; fi; rm -rf -- "${S:?}"' EXIT

mv -f -- "$S/raven.toml" "$DIR/raven.toml"
mv -f -- "$S/ravenconf.py" "$DIR/ravenconf.py"
mv -f -- "$S/bin/mm-in.py" "$DIR/bin/mm-in.py"
if [ -d "$DIR/site" ]; then mv -- "$DIR/site" "$S/site.old"; fi   # the two moves follow each other directly
mv -- "$S/site" "$DIR/site"
install -m 644 "$S/machine-monitor-page.service" "$UNIT"
install -m 644 "$S/machine-monitor-page.conf" "$TMPF"
systemd-tmpfiles --create "$TMPF"
systemctl daemon-reload
systemctl enable machine-monitor-page.service >/dev/null 2>&1
systemctl restart machine-monitor-page.service

answering() {
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    curl -fsS -o /dev/null "http://127.0.0.1:$PORT/api/machines" 2>/dev/null && return 0
    sleep 1
  done
  return 1
}
if ! answering; then
  echo "the new page does not answer on 127.0.0.1:$PORT"
  exit 1          # the EXIT trap puts the previous version back
fi
if [ "$RESTART_RX" = 1 ]; then
  pkill -u "$U" -f -- "$DIR/bin/mm-in\.py [a-z0-9-]+$" || true
  echo "ended the running receivers; the pushers reconnect on the new code"
fi
trap 'rm -rf -- "${S:?}"' EXIT
echo "installed: page answering on 127.0.0.1:$PORT; roll back with: sudo raven-rollback-hub $P"
