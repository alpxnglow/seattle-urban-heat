"""Convert VIIRS VNP21A2 LST GeoTIFFs to value-encoded PMTiles, one archive per date.

Each tile is a 256x256 RGBA image (lossless WebP or PNG) in Web Mercator:
    R, G = stored uint16 value (R = high byte) = round(raw / quant_step).
           Kelvin = stored * value_scale, value_scale = 0.02 * quant_step.
    B    = 255 if QC is good (QC_Day bits 0-1 == 0), else 0. At zooms below the
           max, B = 255 when the majority of contributing pixels are good.
    A    = 255 for data, 0 for nodata.

Max zoom uses an exact nearest-neighbour pixel lookup (source values unchanged); lower
zooms are 2x2 means of valid pixels.

Usage:
    python -m pipeline.make_tiles --dates 20180704 20180712
    python -m pipeline.make_tiles --all --workers 4
    python -m pipeline.make_tiles --manifest-only
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from PIL import Image
from pmtiles.tile import Compression, TileType, zxy_to_tileid
from pmtiles.writer import Writer
from rasterio.warp import transform, transform_bounds

from . import config as C
from .inventory import Composite, find_composites
from .study_areas import load_study_areas

MERC_HALF = 20037508.342789244
WEB_MERCATOR = "EPSG:3857"


# --------------------------------------------------------------------------- grid
def merc_res(z: int) -> float:
    return 2 * MERC_HALF / (C.TILE_SIZE * 2 ** z)


def target_grid(sample: Path) -> dict:
    """Max-zoom-aligned Web Mercator grid covering the source raster."""
    z = C.MAX_ZOOM
    span = C.TILE_SIZE * merc_res(z)
    with rasterio.open(sample) as src:
        minx, miny, maxx, maxy = transform_bounds(src.crs, WEB_MERCATOR, *src.bounds, densify_pts=101)
        lonlat = transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=101)
    tx0 = math.floor((minx + MERC_HALF) / span)
    tx1 = math.floor((maxx + MERC_HALF) / span)
    ty0 = math.floor((MERC_HALF - maxy) / span)
    ty1 = math.floor((MERC_HALF - miny) / span)
    return {
        "tx0": tx0, "ty0": ty0,
        "ntx": tx1 - tx0 + 1, "nty": ty1 - ty0 + 1,
        "lonlat": [round(v, 5) for v in lonlat],
    }


def grid_transform(grid: dict) -> Affine:
    res = merc_res(C.MAX_ZOOM)
    span = C.TILE_SIZE * res
    return Affine(res, 0, -MERC_HALF + grid["tx0"] * span, 0, -res, MERC_HALF - grid["ty0"] * span)


def index_map_path(grid: dict) -> Path:
    return C.CACHE_DIR / f"index_z{C.MAX_ZOOM}_{grid['tx0']}_{grid['ty0']}_{grid['ntx']}_{grid['nty']}.npy"


def build_index_map(grid: dict, sample: Path) -> Path:
    """Exact nearest-neighbour lookup from max-zoom Mercator pixels to source pixels.

    Every date shares the same source grid, so this is computed once and cached:
    index[r, c] = flat source pixel index whose cell contains the Mercator pixel
    centre (exact PROJ transform, no warp approximation), or -1 outside.
    """
    path = index_map_path(grid)
    if path.exists():
        return path
    T = C.TILE_SIZE
    H, W = grid["nty"] * T, grid["ntx"] * T
    dt = grid_transform(grid)
    with rasterio.open(sample) as src:
        inv, crs, sw, sh = ~src.transform, src.crs, src.width, src.height
    index = np.empty((H, W), np.int32)
    xs = dt.c + (np.arange(W) + 0.5) * dt.a
    step = 64
    for r0 in range(0, H, step):
        r1 = min(H, r0 + step)
        ys = dt.f + (np.arange(r0, r1) + 0.5) * dt.e
        gx, gy = np.meshgrid(xs, ys)
        sx, sy = transform(WEB_MERCATOR, crs, gx.ravel(), gy.ravel())
        col, row = inv * (np.asarray(sx), np.asarray(sy))
        col, row = np.floor(col).astype(np.int64), np.floor(row).astype(np.int64)
        inside = (col >= 0) & (col < sw) & (row >= 0) & (row < sh)
        index[r0:r1] = np.where(inside, row * sw + col, -1).reshape(r1 - r0, W)
    C.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.npy")
    np.save(tmp, index)
    os.replace(tmp, path)
    return path


def _lookup(src_path: Path, index: np.ndarray, fill) -> np.ndarray:
    with rasterio.open(src_path) as src:
        flat = src.read(1).ravel()
    out = flat[np.maximum(index, 0)]
    out[index < 0] = fill
    return out


# --------------------------------------------------------------------------- pyramid
def _halve(arrs, tx, ty):
    """2x2-sum a list of arrays after padding so the tile origin/extent are even."""
    T = C.TILE_SIZE
    h, w = arrs[0].shape
    pt, pl = (ty % 2) * T, (tx % 2) * T
    pb, pr = (-(h + pt)) % (2 * T), (-(w + pl)) % (2 * T)
    out = []
    for a in arrs:
        a = np.pad(a, ((pt, pb), (pl, pr)))
        H, W = a.shape
        out.append(a.reshape(H // 2, 2, W // 2, 2).sum(axis=(1, 3), dtype=np.uint32))
    return out, (tx - tx % 2) // 2, (ty - ty % 2) // 2


def quantize(raw, q: int):
    """Raw LST (float or int, valid pixels only) -> stored uint16 value (>= 1)."""
    return np.clip(np.rint(np.asarray(raw, np.float64) / q), 1, 65535).astype(np.uint16)


def _encode(total, count, good, fmt: str, q: int) -> bytes | None:
    if not count.any():
        return None
    valid = count > 0
    val = np.zeros(total.shape, np.uint16)
    mean = np.zeros(total.shape, np.float64)
    np.divide(total, count, out=mean, where=valid)
    val[valid] = quantize(mean[valid], q)
    rgba = np.zeros(total.shape + (4,), np.uint8)
    rgba[..., 0] = val >> 8
    rgba[..., 1] = val & 0xFF
    rgba[..., 2] = np.where(valid & (2 * good >= count), 255, 0)
    rgba[..., 3] = np.where(valid, 255, 0)
    buf = io.BytesIO()
    img = Image.fromarray(rgba, "RGBA")
    if fmt == "webp":
        img.save(buf, format="WEBP", lossless=True, quality=50, method=2, exact=True)
    else:
        img.save(buf, format="PNG", compress_level=6)
    return buf.getvalue()


def _emit_level(z, total, count, good, tx0, ty0, out, fmt, q):
    T = C.TILE_SIZE
    nty, ntx = total.shape[0] // T, total.shape[1] // T
    for j in range(nty):
        for i in range(ntx):
            sl = (slice(j * T, (j + 1) * T), slice(i * T, (i + 1) * T))
            data = _encode(total[sl], count[sl], good[sl], fmt, q)
            if data is not None:
                out.append((zxy_to_tileid(z, tx0 + i, ty0 + j), data))


# --------------------------------------------------------------------------- per date
def process_date(comp: Composite, grid: dict, out_dir: Path, fmt: str = C.TILE_FORMAT,
                 q: int = C.QUANT_STEP) -> dict:
    t0 = time.perf_counter()
    index = np.load(index_map_path(grid), mmap_mode="r")
    lst = _lookup(comp.lst, index, C.LST_NODATA)
    qc = _lookup(comp.qc, index, 255)     # QC 0 means "good"; validity comes from LST
    del index

    valid = lst != C.LST_NODATA
    good = valid & ((qc & C.QC_GOOD_MASK) == 0)
    del qc

    # Per-date statistics in Celsius.
    vals_c = lst[valid].astype(np.float32) * C.LST_SCALE - 273.15
    p2, p50, p98 = (float(v) for v in np.percentile(vals_c, [2, 50, 98])) if vals_c.size else (0, 0, 0)
    n_valid = int(valid.sum())
    stats = {
        "date": comp.date,
        "p2": round(p2, 2), "p50": round(p50, 2), "p98": round(p98, 2),
        "valid_px": n_valid,
        "good_frac": round(int(good.sum()) / n_valid, 4) if n_valid else 0.0,
    }
    del vals_c

    tiles: list[tuple[int, bytes]] = []
    # Max zoom: one source pixel per Mercator pixel, so keep compact dtypes;
    # _halve() widens to uint32 for the summed overview levels.
    total, count, goodc = lst, valid.view(np.uint8), good.view(np.uint8)
    del lst, valid, good
    tx, ty = grid["tx0"], grid["ty0"]
    _emit_level(C.MAX_ZOOM, total, count, goodc, tx, ty, tiles, fmt, q)
    for z in range(C.MAX_ZOOM - 1, C.MIN_ZOOM - 1, -1):
        (total, count, goodc), tx, ty = _halve([total, count, goodc], tx, ty)
        _emit_level(z, total, count, goodc, tx, ty, tiles, fmt, q)

    tiles.sort(key=lambda t: t[0])
    final = out_dir / f"lst_{comp.date}.pmtiles"
    tmp = final.with_suffix(".pmtiles.tmp")
    w, s, e, n = grid["lonlat"]
    with open(tmp, "wb") as f:
        writer = Writer(f)
        for tid, data in tiles:
            writer.write_tile(tid, data)
        writer.finalize(
            {
                "tile_type": TileType.WEBP if fmt == "webp" else TileType.PNG,
                "tile_compression": Compression.NONE,
                "min_lon_e7": int(w * 1e7), "min_lat_e7": int(s * 1e7),
                "max_lon_e7": int(e * 1e7), "max_lat_e7": int(n * 1e7),
                "center_zoom": 4,
            },
            {
                "name": f"VIIRS VNP21A2 LST Day {comp.date}",
                "encoding": "RG=uint16 stored value (K = stored*value_scale), B=255 good QC, A=255 valid",
                "quant_step": q,
                "value_scale": C.LST_SCALE * q,
                "source": comp.lst.name,
            },
        )
    stats.update(format=fmt, quant_step=q, tiles=len(tiles), bytes=tmp.stat().st_size, seconds=round(time.perf_counter() - t0, 1))
    side = out_dir / f"lst_{comp.date}.json"
    side.write_text(json.dumps(stats))
    os.replace(tmp, final)   # archive appears only once complete
    return stats


# --------------------------------------------------------------------------- manifest
def _nice_floor(v, step=5):
    return math.floor(v / step) * step


def _nice_ceil(v, step=5):
    return math.ceil(v / step) * step


def write_manifest(out_dir: Path, grid: dict, strict: bool = True) -> dict | None:
    """Rebuild manifest.json. With strict=False, mixed encodings (normal midway
    through a --force rebuild) skip the write instead of raising."""
    entries = []
    encodings = {}
    for pm in sorted(out_dir.glob("lst_*.pmtiles")):
        side = pm.with_suffix(".json")
        if not side.exists():
            continue
        st = json.loads(side.read_text())
        enc = (st.pop("format", "png"), st.pop("quant_step", 1))
        encodings.setdefault(enc, []).append(st["date"])
        start = datetime.strptime(st["date"], "%Y%m%d")
        st["end"] = (start + timedelta(days=C.COMPOSITE_DAYS - 1)).strftime("%Y%m%d")
        st["file"] = pm.name
        for k in ("tiles", "bytes", "seconds"):
            st.pop(k, None)
        entries.append(st)
    if len(encodings) > 1:
        if not strict:
            return None
        detail = "; ".join(f"{f} step {q}: {len(d)} dates (e.g. {d[0]})" for (f, q), d in encodings.items())
        raise SystemExit(f"Mixed tile encodings in {out_dir}: {detail}. Rebuild with --force.")
    fmt, q = next(iter(encodings)) if encodings else (C.TILE_FORMAT, C.QUANT_STEP)
    if entries:
        lo = float(np.percentile([e["p2"] for e in entries], 1))
        hi = float(np.percentile([e["p98"] for e in entries], 99))
        scale = {"min_c": _nice_floor(lo), "max_c": _nice_ceil(hi)}
    else:
        scale = {"min_c": -10, "max_c": 60}
    manifest = {
        "title": "VIIRS daytime land surface temperature (VNP21A2, 8-day, ~1 km)",
        "lst_scale": C.LST_SCALE,
        "quant_step": q,
        "value_scale": C.LST_SCALE * q,   # Kelvin = stored value * value_scale
        "tile_format": fmt,
        "minzoom": C.MIN_ZOOM,
        "maxzoom": C.MAX_ZOOM,
        "bounds": grid["lonlat"],
        "scale": scale,
        "areas": load_study_areas(),
        "dates": entries,
    }
    tmp = out_dir / "manifest.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=1))
    os.replace(tmp, out_dir / "manifest.json")
    return manifest


# --------------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dates", nargs="+", metavar="YYYYMMDD")
    g.add_argument("--all", action="store_true")
    g.add_argument("--manifest-only", action="store_true")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--format", choices=["webp", "png"], default=C.TILE_FORMAT)
    ap.add_argument("--quant", type=int, default=C.QUANT_STEP,
                    help="value step in raw units (1 = exact 0.02 K, 5 = 0.1 K)")
    ap.add_argument("--force", action="store_true", help="rebuild dates that already exist")
    args = ap.parse_args(argv)

    comps = find_composites()
    if not comps:
        sys.exit(f"No VIIRS LST files found under {C.VIIRS_DIR}. Set UHI_DATA or link your "
                 "data folder to ./data (see README).")
    by_date = {c.date: c for c in comps}
    out_dir = C.TILES_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.tmp"):
        stale.unlink()
    grid = target_grid(comps[0].lst)
    t_idx = time.perf_counter()
    if not index_map_path(grid).exists():
        print("building pixel index map (once)...", flush=True)
    build_index_map(grid, comps[0].lst)
    if time.perf_counter() - t_idx > 1:
        print(f"  index map ready in {time.perf_counter() - t_idx:.0f} s", flush=True)

    if args.manifest_only:
        m = write_manifest(out_dir, grid)
        print(f"manifest: {len(m['dates'])} dates, scale {m['scale']}")
        return

    if args.all:
        todo = comps
    else:
        missing = [d for d in args.dates if d not in by_date]
        if missing:
            sys.exit(f"Unknown dates: {missing}. Run `python -m pipeline.inventory` to list them.")
        todo = [by_date[d] for d in args.dates]
    if not args.force:
        todo = [c for c in todo if not (out_dir / f"lst_{c.date}.pmtiles").exists()]

    print(f"grid: {grid['ntx']}x{grid['nty']} tiles at z{C.MAX_ZOOM}; {len(todo)} dates to build "
          f"with {args.workers} workers -> {out_dir}", flush=True)
    t0 = time.perf_counter()
    done = 0
    try:
        if args.workers <= 1:
            for c in todo:
                st = process_date(c, grid, out_dir, args.format, args.quant)
                done += 1
                print(f"[{done}/{len(todo)}] {st['date']}: {st['tiles']} tiles, "
                      f"{st['bytes'] / 1e6:.1f} MB, {st['seconds']} s", flush=True)
        else:
            with ProcessPoolExecutor(max_workers=args.workers) as ex:
                futs = {ex.submit(process_date, c, grid, out_dir, args.format, args.quant): c for c in todo}
                for fut in as_completed(futs):
                    st = fut.result()
                    done += 1
                    el = time.perf_counter() - t0
                    eta = el / done * (len(todo) - done)
                    print(f"[{done}/{len(todo)}] {st['date']}: {st['tiles']} tiles, "
                          f"{st['bytes'] / 1e6:.1f} MB, {st['seconds']} s  (ETA {eta / 60:.0f} min)",
                          flush=True)
                    if done % 20 == 0:
                        write_manifest(out_dir, grid, strict=False)
    finally:
        m = write_manifest(out_dir, grid)
        print(f"manifest: {len(m['dates'])} dates, fixed scale {m['scale']['min_c']}..{m['scale']['max_c']} C; "
              f"total {time.perf_counter() - t0:.0f} s", flush=True)


if __name__ == "__main__":
    main()
