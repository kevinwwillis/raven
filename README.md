# Raven

A live page for all your Linux machines: one tab per machine and an Overview that compares them, each with the last
hour of CPU (every thread), memory, swap, NVIDIA GPUs (use, VRAM, power, temperature), network, disk activity, disk
space and the busiest processes. Refreshes every 1 to 60 seconds, set per machine from the page. Works on a desktop
browser and a phone.

![Overview of five machines](docs/screenshots/overview.png)

| A server running jobs on two GPUs | A desktop | A home server |
|---|---|---|
| ![gpu-server-1 machine tab](docs/screenshots/gpu-server-1.png) | ![workstation machine tab](docs/screenshots/workstation.png) | ![homelab machine tab](docs/screenshots/homelab.png) |

The screenshots show five real machines in use; machine, user, process and disk names and command lines were
replaced before they were taken.

## What it is

- **One page, no agents to manage.** Each machine runs a small collector and a pusher as systemd services; one machine
  (the hub) receives everything and serves the page. No database, no time-series server, no web framework: Python's
  standard library on the hub, plus [psutil](https://github.com/giampaolo/psutil) and NVIDIA's
  [nvidia-ml-py](https://pypi.org/project/nvidia-ml-py/) on the machines.
- **Built for a private network.** The page server listens on 127.0.0.1 only; you put it on your
  [Tailscale](https://tailscale.com) network with `tailscale serve` (or behind any reverse proxy you trust). The page
  has no sign-in of its own.
- **Machines push; the hub never logs in to them.** Each machine sends its readings over ssh with its own key, which
  the hub's `authorized_keys` limits to one command (the receiver, for that machine name only) from one address. A
  machine behind NAT or asleep half the day is fine: when it stops reporting, the page says since when.
- **Honest about missing data.** A reading that failed shows "–", never 0. A machine that stopped reporting is grayed
  and labeled stale, with the time of its last report.
- **Private command lines stay private.** Words you list in the config cut matching command lines down to the program
  name on the machine itself, before they are sent, and again on the hub.

The page lets you pick which panels each tab shows, drag them around a grid, resize them, combine a machine's GPUs into
one panel, and set each machine's refresh interval. Those settings are stored on the hub, so every browser sees the
same layout.

## Requirements

- **Machines:** Linux with systemd and Python 3.11 or newer as `/usr/bin/python3` (Debian 12, Ubuntu 24.04 or newer).
  NVIDIA GPUs are read through NVML (the driver's library); other GPUs are not shown. The collector installs
  `python3-psutil` (and `python3-pynvml` on machines with NVIDIA GPUs) from apt; on a distribution without apt, install
  psutil and nvidia-ml-py for `/usr/bin/python3` first. The account you reach each machine with over ssh needs
  passwordless sudo, because the install scripts run sudo over ssh without a terminal.
- **Hub:** one of those machines (it can monitor itself too), always on, with sshd on port 22, reachable from the
  others over ssh, for example over Tailscale. The hub installer also needs `curl` and `ss` (iproute2).
- **Your PC:** Linux (the scripts use GNU coreutils), bash, ssh and Python 3.11 or newer. Run every script from the
  repo root.

## Quick start

1. **Config.** Copy `raven.example.toml` to `raven.toml` and fill it in: the hub's address and host key (the `SHA256:…`
   part of `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the hub), the hub account and install folder, the address you
   will open the page at (`hub.page_origins`, see step 4), and one `[[machines]]` entry per machine. `python3
   ravenconf.py check raven.toml` checks it. Keep `raven.toml` out of git if you fork the repo: it holds your addresses
   and privacy words.
2. **Hub account.** On the hub, an account to own Raven's files and receive the pushes (`hub.user`, for example
   `raven`), with a login shell (the push keys' forced command runs through it), passwordless sudo (for the install
   script), and your own ssh key in its `~/.ssh/authorized_keys` (so the scripts can reach it as `hub.ssh`).
3. **Install the hub:**

   ```bash
   hub/deploy-hub.sh
   ```

   It copies the receiver, the page server and the config to the hub and installs them in `hub.dir` with a systemd
   unit (`machine-monitor-page.service`). Every file is staged and checked before anything is switched; what it
   replaces is kept in `<hub.dir>/prev-<time>/`, and it rolls back by itself if the new page does not answer.
4. **Put the page on your tailnet** (once), on the hub, with a free HTTPS port:

   ```bash
   sudo tailscale serve --bg --https=8458 http://127.0.0.1:18120
   ```

   The page server accepts layout and settings changes only from the addresses in `hub.page_origins`, here
   `https://<hub>.<tailnet>.ts.net:8458`. If that address was not in `raven.toml` yet, add it and run
   `hub/deploy-hub.sh` again (the hub reads its own copy of the config).

5. **Each machine.** From your PC, for each machine (`--local` for the one you are on):

   ```bash
   pusher/deploy-push.sh <machine> <ssh destination> /var/lib/raven/live.json --with-collector
   ```

   This installs the collector (`raven-collect.service`) and the pusher on that machine and prints the machine's push
   key, as a line `PUBKEY ssh-ed25519 AAAA… mm-push <machine>`. The machine must reach the hub at this point: the
   installer pins the hub's host key and refuses if it does not match `hub.host_key`. Allow the key on the hub, from
   the IPv4 address the hub sees the machine at (its Tailscale address, say), passing the part after `PUBKEY `:

   ```bash
   pusher/authorize-on-hub.sh <machine> <address> 'ssh-ed25519 AAAA… mm-push <machine>'
   ```

   Then start pushing:

   ```bash
   pusher/deploy-push.sh <machine> <ssh destination> /var/lib/raven/live.json --start-stream
   ```

   The hub itself needs no key when `hub.machine` names its entry in `[[machines]]`: deploy to it with
   `--with-collector --start-stream` in one go.

Open the page at the address you served it on. A machine shows up within seconds of its first push.

## Privacy

`[privacy]` in `raven.toml`:

- `redact`: lists of words. A process whose command line (or working folder) holds all the words of one entry is sent
  as its program name only, marked redacted. Case is ignored, and a space also matches `-`, `_` and other separators,
  so `["my files", "private"]` also catches `my_files` and `my%20files`.
- `containers`: words in Docker container names. Every process inside a matching container is sent as its program
  name only.

The collector applies these on the machine before anything leaves it; the hub's receiver applies them again to what it
stores. The page never shows a machine's own host name, only the name you gave it in the config.

Everything else in a command line is sent and shown, so a password or token passed as a program argument shows up in
the processes panel. Add a `redact` entry for such programs. On the machines the collector's files are readable by root
only, and on the hub the stored readings by the hub account only.

## Security model

- **Who can see the page:** anyone who can reach it. `tailscale serve` shares it with every device on your tailnet
  and nothing else; the page has no sign-in of its own. Never use `tailscale funnel` (or any public proxy) for it.
  The page server answers only to its own addresses (127.0.0.1, localhost and `hub.page_origins`), which stops a web
  page elsewhere from reading it through a name of its own (DNS rebinding), and accepts changes only from those
  origins.
- **What a push key can do:** run the receiver for its own machine name, from the one address it was allowed from,
  with no shell, port forwarding or terminal (`restrict`). The receiver takes at most 1 MB per reading, checks that it
  is a JSON object of finite numbers and a newer reading than the last, and can write only that machine's two files.
- **The hub account** receives the pushes and runs the page server, and the install scripts need it to have
  passwordless sudo (step 2). A flaw in the receiver or the page server would therefore give an attacker root on the
  hub; use a hub that holds nothing more valuable than the readings, or remove the sudo rule between installs.
- **Root on each machine:** the collector (it reads every process's command line, for the processes panel) and the
  pusher, whose ssh key is `/root/.ssh/mm_push_ed25519`. If the hub monitors itself, its collector and pusher run as
  root too.
- **Addresses:** the scripts reach the hub on ssh port 22 at `hub.address` (an IPv4 address or a host name), and a
  push key is limited to one IPv4 address.

## How it works

```
 each machine                                       hub
┌───────────────────────────┐   ssh, one forced   ┌───────────────────────────────────────────┐
│ raven-collect.service     │   command per key   │ bin/mm-in.py <machine>  (the receiver)    │
│  live.json      every 10 s├────────────────────►│  checks each file, stamps the hub's time, │
│  live-now.json  1-60 s    │   mm-pushd.service  │  writes state/<machine>.json              │
└───────────────────────────┘   (one open stream) │                                           │
                                                  │ site/server.py  127.0.0.1:18120           │
            browser ◄── tailscale serve ──────────┤  serves the page and /api/machines        │
                                                  └───────────────────────────────────────────┘
```

- `live.json` holds the values now, the last hour at 10-second steps, and the raw counters (so a restarted collector
  keeps its history and rates). `live-now.json` holds the values now and the processes, at the interval set on the
  page; the hub hands that interval back to the pusher with each acknowledgment.
- The receiver accepts only a newer reading than the one it has (judged by boot id and uptime, not the machine's
  clock), and the page judges freshness by the time the hub received a file, so a machine with a wrong clock still
  lines up and a stuck collector shows as stale.
- `collector/`: the collector. `pusher/`: the pusher and the install scripts for a machine. `receiver/`: the receiver.
  `site/`: the page server and the page (plain JavaScript, no build step). `hub/`: the hub's install, deploy and
  rollback scripts. `ravenconf.py`: reads and checks `raven.toml` for all of them.

## Updating and rolling back

- Hub: run `hub/deploy-hub.sh` again (add `--restart-receivers` when `receiver/mm-in.py` changed). To go back:
  `sudo raven-rollback-hub <hub.dir>/prev-<time>` on the hub.
- A machine: `pusher/deploy-push.sh <machine> <ssh destination> /var/lib/raven/live.json --with-collector --start-stream`.
  The collector's installer keeps the files it replaces in `/var/lib/raven-install/prev-<time>/`, the pusher's in
  `/var/lib/machine-monitor-push/prev-<time>/`.
- Remove a machine: allow its key no more with `pusher/uninstall-push.sh --hub <machine>` (from your PC; this also
  removes its readings on the hub). Then, on the machine, remove the pusher with the same script
  (`scp pusher/uninstall-push.sh <ssh destination>:` and `sudo ./uninstall-push.sh --machine` there) and the collector
  with `sudo systemctl disable --now raven-collect.service`, then delete `/etc/systemd/system/raven-collect.service`,
  `/usr/local/lib/raven`, `/var/lib/raven` and `/var/lib/raven-install`, and run `sudo systemctl daemon-reload`.

## Try it without any machines

```bash
D=$(mktemp -d)
python3 tools/demo.py "$D" --loop &
RAVEN_CONFIG=raven.demo.toml MM_STATE_DIR="$D" MM_NOW_DIR="$D" python3 site/server.py
```

Then open <http://127.0.0.1:18195>. Press Ctrl-C to stop the page; `kill %1` stops the demo generator.
`tools/demo.py` makes up five machines (names, hardware, processes and readings)
and runs them through the collector's own code, so the page sees exactly what real machines would send; one of them
stopped reporting 20 minutes ago, to show a stale machine. It needs psutil installed, and reads nothing from the
machine it runs on.

## Tests

```bash
python3 -m pytest
```

They need pytest and psutil; the page's JavaScript tests also need Node.js.

## License

[MIT](LICENSE)
