#!/usr/bin/env python3
"""Move a layout.json stored by older versions to the new shape: each view's "sizes" ({id: "WxH"}) become "pos"
({id: [column, row, width, height]}), placed exactly where the page drew them before (in panel order, each in the first
free spot, on the same number of columns), and "sizes" is dropped. A layout already in the new shape is left alone.

    python3 migrate_layout.py <state dir>     (stop machine-monitor-page first; it keeps layout.json.pre-008)

Standard library only. Prints what it changed.
"""
import json
import os
import shutil
import sys
import tempfile

SIZES = {"1x1": (1, 1), "2x1": (2, 1), "1x2": (1, 2), "2x2": (2, 2)}


def auto_cols(whs):
    """The page's column count in Auto (app.js gridStyle in those versions)."""
    n = sum(w * h for w, h in whs)
    base = {1: 1, 2: 2, 3: 3, 4: 2}.get(n, 3)
    return max([base] + [w for w, _ in whs])


def place(panels, sizes):
    whs = [SIZES.get(sizes.get(i, "1x1"), (1, 1)) for i in panels]
    cols, occ, pos = auto_cols(whs) if whs else 1, set(), {}
    for i, (w0, h) in zip(panels, whs):
        w, y = min(w0, cols), 0
        while i not in pos:
            for x in range(cols - w + 1):
                cells = {(x + a, y + b) for a in range(w) for b in range(h)}
                if not cells & occ:
                    occ |= cells
                    pos[i] = [x, y, w, h]
                    break
            y += 1
    return pos


def migrate(d):
    changed = []
    for v, x in d.get("views", {}).items():
        if "sizes" not in x:
            continue
        sizes = x.pop("sizes")
        if "panels" in x and "pos" not in x:
            x["pos"] = place(x["panels"], sizes)
            changed.append(f"{v}: {x['pos']}")
        else:
            changed.append(f"{v}: sizes dropped (no panel list, nothing placed)")
    return changed


def main(state_dir):
    path = os.path.join(state_dir, "layout.json")
    if not os.path.exists(path):
        print("no layout.json; nothing to move")
        return 0
    with open(path, encoding="utf-8") as fh:
        d = json.load(fh)
    changed = migrate(d)
    if not changed:
        print("layout.json is already in the new shape")
        return 0
    shutil.copy2(path, path + ".pre-008")
    fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=".layout.json.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(d, fh, separators=(",", ":"))
    os.chmod(tmp, os.stat(path).st_mode & 0o777)   # the same mode as before (the server writes it 0644)
    os.replace(tmp, path)
    print("moved to positions (old file kept as layout.json.pre-008):")
    for c in changed:
        print("  " + c)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]) if len(sys.argv) == 2 else (print(__doc__) or 2))
