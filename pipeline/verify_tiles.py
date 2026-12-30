"""Check that max-zoom tile pixels match the source GeoTIFF.

For random pixels of random max-zoom tiles, take the Web Mercator pixel centre,
transform it exactly to the source CRS, read the source LST/QC pixel there and
compare with the decoded tile value.

    python -m pipeline.verify_tiles 20180712 [--n 300]
"""
from __future__ import annotations

import argparse
import io
import random
import sys

import numpy as np
import rasterio
from PIL import Image
from pmtiles.reader import MmapSource, Reader, all_tiles
from rasterio.warp import transform

from . import config as C
from .inventory import find_composites
from .make_tiles import MERC_HALF, merc_res, quantize


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("dates", nargs="+")
    ap.add_argument("--n", type=int, default=300, help="pixels to check per date")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    comps = {c.date: c for c in find_composites()}
    unknown = [d for d in args.dates if d not in comps]
    if unknown:
        sys.exit(f"Not composite dates: {unknown}. Run `python -m pipeline.inventory` to list them.")
    rng = random.Random(args.seed)
    failed = False

    for date in args.dates:
        comp = comps[date]
        path = C.TILES_DIR / f"lst_{date}.pmtiles"
        with open(path, "rb") as f:
            reader = Reader(MmapSource(f))
            meta = reader.metadata()
            q = int(meta.get("quant_step", 1))
            ztiles = [(zxy, data) for zxy, data in all_tiles(reader.get_bytes) if zxy[0] == C.MAX_ZOOM]
        res = merc_res(C.MAX_ZOOM)
        xs, ys, tile_vals = [], [], []
        tries = 0
        while len(tile_vals) < args.n and tries < args.n * 50:
            tries += 1
            (z, tx, ty), data = rng.choice(ztiles)
            a = np.asarray(Image.open(io.BytesIO(data)).convert("RGBA"))
            px, py = rng.randrange(C.TILE_SIZE), rng.randrange(C.TILE_SIZE)
            r, g, b, al = (int(v) for v in a[py, px])
            # Half of the samples from data pixels, the rest anywhere (to test nodata).
            if al == 0 and len(tile_vals) % 2 == 0:
                continue
            xs.append(-MERC_HALF + (tx * C.TILE_SIZE + px + 0.5) * res)
            ys.append(MERC_HALF - (ty * C.TILE_SIZE + py + 0.5) * res)
            tile_vals.append((r << 8 | g, b == 255, al == 255))

        with rasterio.open(comp.lst) as src, rasterio.open(comp.qc) as qsrc:
            sx, sy = transform("EPSG:3857", src.crs, xs, ys)
            lst = src.read(1)
            qc = qsrc.read(1)
            inv = ~src.transform
            ok = mism = edge = 0
            examples = []
            for (v, good, valid), x, y in zip(tile_vals, sx, sy):
                col, row = inv * (x, y)
                c, r_ = int(np.floor(col)), int(np.floor(row))
                if not (0 <= r_ < src.height and 0 <= c < src.width):
                    sv, sq = 0, 0
                else:
                    sv, sq = int(lst[r_, c]), int(qc[r_, c])
                s_valid = sv != C.LST_NODATA
                s_good = s_valid and (sq & C.QC_GOOD_MASK) == 0
                expect = int(quantize(np.array([sv], np.uint16), q)[0]) if s_valid else 0
                match = (valid == s_valid) and (not valid or (v == expect and good == s_good))
                if match:
                    ok += 1
                    continue
                # Pixel centres within 1% of a source pixel edge can legitimately
                # round either way in GDAL's approximate transformer.
                fc, fr = col - np.floor(col), row - np.floor(row)
                if min(fc, 1 - fc, fr, 1 - fr) < 0.01:
                    edge += 1
                else:
                    mism += 1
                    if len(examples) < 5:
                        examples.append((x, y, v, valid, good, expect, s_valid, s_good))
        n = len(tile_vals)
        nvalid = sum(1 for t in tile_vals if t[2])
        print(f"{date}: {ok}/{n} exact ({nvalid} data, {n - nvalid} nodata samples), "
              f"{edge} edge-rounding, {mism} mismatches  [quant_step={q}]")
        for ex in examples:
            print("   mismatch:", ex)
        if mism:
            failed = True
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
