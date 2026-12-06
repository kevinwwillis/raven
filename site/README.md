# The page and its server

An Overview tab and a tab per machine, from the files the receiver stores on the hub. Plain JavaScript and CSS, no
build step; the server is Python's standard library.

## server.py

Listens on 127.0.0.1 at `hub.page_port` (default 18120) and serves `static/` (a fixed list of files) and:

- `/api/machines`: each machine's `<machine>.json` from the state folder, with its state (`live` when the hub received
  it at most 30 s ago, else `stale`; `never` when there is no file; `bad` when it cannot be read or is not a reading
  for that machine) and its age. The `raw` and `day` fields are left out of the reply.
- `/api/now`: each machine's `<machine>.now.json` (the values now and the processes, at the machine's interval), judged
  the same way.
- `/api/settings`: GET and PUT of the refresh intervals (`{"default": 10, "machines": {"server2": 2}}`, whole seconds
  1-60), stored in `settings.json`. The receiver hands each machine its interval.
- `/api/layout`: the layout every browser shares (the panels of each view, their places on the grid, the grid size,
  combined GPUs, plot choices), stored in `layout.json`.

Changes (PUT and PATCH) are refused from any origin not listed in `hub.page_origins`. `settings.json` and `layout.json`
are the only files the server writes. `MM_STATE_DIR`, `MM_NOW_DIR` and `MM_PORT` override the state folder, the folder
of the now files and the port (for tests and the demo).

## static/

- `common.js` fetches `/api/machines` every 10 s and `/api/now` at the fastest live machine's interval (not while the
  tab is hidden), HTML-escapes every string from a machine's file, and keeps the plotted history.
- `app.js` draws the tab bar, the Overview, each machine's tab, the grid of panels and the processes panel.
- `layout.js` reads and saves the shared layout; `settings.js` is the refresh-interval dialog.

How the page shows things:

- A value that is missing, null or of the wrong type shows "–", never 0. A plot's scale comes from a known total or
  limit, or else from its data.
- A machine is never left out silently: a stale machine is grayed with the time of its last report, and each Overview
  panel names the machines it does not show and why.
- Plots place each reading by the time the hub received it (corrected by the machine's own time stamps), so a machine
  with a wrong clock still lines up. A gap over 60 s breaks the line.
- Zram and swap files are kept apart, never added up as capacity. Bind mounts of one device are one disk; /boot and
  /boot/efi are left out. Network totals count only physical interfaces (names starting en, eth, wl, ww), so bridges
  and virtual interfaces that carry the same traffic are not counted twice.
- Disk used % is `used / (used + available)`, as `df` reports it.
- The machine's own host name is never shown, only the name from `raven.toml`.
- Below 900 px wide (a phone, or an unfolded foldable) panels stack one per row.

## Layout changes between versions

A release that changes the stored layout's shape says so. Stop the page (`sudo systemctl stop machine-monitor-page`),
run `sudo -u <hub user> python3 site/migrate_layout.py <hub dir>/state` (it keeps the old file as
`layout.json.pre-008`), then deploy. A new server refuses every layout change (409) until an old file is moved.

## Tests

`python3 -m pytest site/tests` (`test_common_js.py` and `test_grid_engine.py` need Node.js).
