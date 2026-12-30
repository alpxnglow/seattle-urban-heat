"""Assemble a static demo site (web app + a few dates of tiles) for GitHub Pages.

Copies existing tiles from web/tiles/; it does not read the raw data.
Default: the composite closest to 15 July in each year, ~230 MB.

    python -m pipeline.build_demo                       # -> dist/
    python -m pipeline.build_demo --dates 20180712 20210101 --out dist
    python serve.py --dir dist                          # preview locally
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from datetime import date
from pathlib import Path

import numpy as np

from . import config as C

GITHUB_PAGES_LIMIT = 1_000_000_000   # published site size limit
GITHUB_FILE_LIMIT = 100_000_000      # hard per-file push limit


def closest_per_year(dates: list[str], month: int, day: int) -> list[str]:
    best: dict[str, tuple[int, str]] = {}
    for d in dates:
        y = int(d[:4])
        dist = abs((date(y, int(d[4:6]), int(d[6:])) - date(y, month, day)).days)
        if d[:4] not in best or dist < best[d[:4]][0]:
            best[d[:4]] = (dist, d)
    # Skip years with no composite near the target (e.g. 2012 has only 26 Dec).
    return sorted(d for dist, d in best.values() if dist <= 16)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dates", nargs="+", metavar="YYYYMMDD", help="explicit dates (default: mid-July each year)")
    ap.add_argument("--around", default="07-15", metavar="MM-DD", help="per-year target day (default 07-15)")
    ap.add_argument("--out", type=Path, default=C.REPO_ROOT / "dist")
    args = ap.parse_args(argv)

    manifest = json.loads(C.MANIFEST_PATH.read_text())
    by_date = {e["date"]: e for e in manifest["dates"]}
    if args.dates:
        missing = [d for d in args.dates if d not in by_date]
        if missing:
            sys.exit(f"Not built in {C.TILES_DIR}: {missing}")
        chosen = sorted(args.dates)
    else:
        mm, dd = (int(v) for v in args.around.split("-"))
        chosen = closest_per_year(list(by_date), mm, dd)
    entries = [by_date[d] for d in chosen]

    files = [C.TILES_DIR / e["file"] for e in entries]
    sizes = [f.stat().st_size for f in files]
    if max(sizes) > GITHUB_FILE_LIMIT:
        sys.exit("A tile archive exceeds GitHub's 100 MB file limit.")

    out: Path = args.out.resolve()
    if out == C.REPO_ROOT.resolve() or C.REPO_ROOT.resolve() not in out.parents:
        sys.exit(f"--out must be a folder inside the repo, got {out}")
    if out.exists():
        shutil.rmtree(out)
    web = C.REPO_ROOT / "web"
    shutil.copytree(web, out, ignore=shutil.ignore_patterns("tiles"))
    (out / "tiles").mkdir()
    for f in files:
        shutil.copy2(f, out / "tiles" / f.name)
    (out / ".nojekyll").write_text("")   # serve files as-is

    # Subset manifest: same encoding/bounds/areas; fixed scale from these dates.
    lo = float(np.percentile([e["p2"] for e in entries], 1))
    hi = float(np.percentile([e["p98"] for e in entries], 99))
    sub = dict(manifest)
    sub["dates"] = entries
    sub["scale"] = {"min_c": math.floor(lo / 5) * 5, "max_c": math.ceil(hi / 5) * 5}
    first, last = chosen[0][:4], chosen[-1][:4]
    sub["note"] = (f"Demo: {len(entries)} of {len(manifest['dates'])} dates "
                   f"({'one per year, ' if not args.dates else ''}{first}–{last})")
    (out / "tiles" / "manifest.json").write_text(json.dumps(sub, indent=1))

    total = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(f"{out}: {len(entries)} dates ({', '.join(chosen)}), {total / 1e6:.0f} MB")
    if total > GITHUB_PAGES_LIMIT:
        sys.exit("Over GitHub Pages' 1 GB site limit - choose fewer dates.")


if __name__ == "__main__":
    main()
