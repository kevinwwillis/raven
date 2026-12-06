#!/bin/sh
# Push this machine's live.json to the hub. Run every 10 s by mm-push.timer, as root.
# Replaced by mm-pushd.py (one open connection); kept as its rollback.
# The key can only run mm-in.py <machine> on the hub; the hub's host key is pinned in /root/.ssh/known_hosts.
# On the hub itself (MM_LOCAL=1) the file is handed to mm-in.py directly, without ssh.
# A live file older than MAX_AGE seconds, or dated in the future, is not pushed: a stalled collector must show as stale on the page, and the
# receiver also refuses a reading that is not newer than the one it has.
set -u
LIVE="${MM_LIVE:?MM_LIVE unset}"
MAX_AGE=30
[ -s "$LIVE" ] || { echo "no live file at $LIVE"; exit 1; }
age=$(( $(date +%s) - $(stat -c %Y "$LIVE") ))
if [ "$age" -gt "$MAX_AGE" ]; then echo "live file is ${age} s old; collector stalled? not pushed"; exit 1; fi
if [ "$age" -lt -5 ]; then echo "live file is dated $(( -age )) s in the future (clock changed?); not pushed"; exit 1; fi
if [ "${MM_LOCAL:-0}" = 1 ]; then
  exec runuser -u "${MM_HUB_USER:?}" -- "${MM_HUB_BIN:?}/mm-in.py" "${MM_MACHINE:?}" < "$LIVE"
fi
exec ssh -T -i /root/.ssh/mm_push_ed25519 -o BatchMode=yes -o ConnectTimeout=5 -o ServerAliveInterval=5 -o ServerAliveCountMax=1 \
  -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 -o UserKnownHostsFile=/root/.ssh/known_hosts "${MM_HUB:?}" < "$LIVE"
