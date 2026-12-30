"""Shared settings for the LST tiling pipeline."""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Source data (read-only): ./data by default (gitignored; may be a link to the
# real folder), or wherever the UHI_DATA environment variable points.
DATA_ROOT = Path(os.environ.get("UHI_DATA", REPO_ROOT / "data"))
VIIRS_DIR = DATA_ROOT / "viirs"
PROCESSED_DIR = DATA_ROOT / "processed"

# Generated output (gitignored).
TILES_DIR = REPO_ROOT / "web" / "tiles"
MANIFEST_PATH = TILES_DIR / "manifest.json"
CACHE_DIR = REPO_ROOT / "cache"   # pixel index map (gitignored)

# VNP21A2 LST_Day_1KM encoding.
LST_SCALE = 0.02       # Kelvin = raw * LST_SCALE
LST_NODATA = 0
QC_GOOD_MASK = 0b11    # QC_Day bits 0-1: 0 = good quality, 1 = other quality
COMPOSITE_DAYS = 8

# Web tiles.
TILE_SIZE = 256
MIN_ZOOM = 3
MAX_ZOOM = 8           # ~611 m/px; native data is ~927 m/px
TILE_FORMAT = "webp"   # "webp" (lossless, ~35% smaller) or "png"
QUANT_STEP = 5         # store round(raw / QUANT_STEP); 1 = exact 0.02 K, 5 = 0.1 K steps
