# urban-heat — interactive land surface temperature map

A fast, local web map of VIIRS daytime land surface temperature (VNP21A2, 8-day composites, ~1 km, contiguous US, 2012-12-26 → 2021-12-27, 415 dates).

- **Pipeline (Python):** converts the source GeoTIFFs into one [PMTiles](https://github.com/protomaps/PMTiles) archive per date.
- **Site (plain HTML/CSS/JS, no Node):** Leaflet plus pmtiles.js, both vendored in `web/vendor/`.
- **Server:** `serve.py`, standard library only, with HTTP Range support.

## Quick start

```powershell
# one-time setup (uses your existing Python; nothing installed globally)
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt

# build tiles: a few dates first, then everything
.venv\Scripts\python -m pipeline.make_tiles --dates 20180704 20180712 20180720
.venv\Scripts\python -m pipeline.make_tiles --all --workers 6

# serve
.venv\Scripts\python serve.py          # → http://127.0.0.1:8000  (add --open to launch a browser)
```

### Source data

The pipeline reads (never writes) a data folder that must contain `viirs/<year>/LST_Day_1KM/` and `viirs/<year>/QC_Day/`. Optionally it can also contain `processed/<area>/01_reference/reference_grid.json` for the study-area list. By default this folder is `data/` in the repo, which is gitignored. Either:

```powershell
# point at the folder for this terminal session
$env:UHI_DATA = "D:\path\to\data"

# or link it into the repo once (a directory junction needs no admin rights)
cmd /c mklink /J data "D:\path\to\data"
```

## The map

- **Date slider:** use ‹ ›, the arrow keys, or ▶ (space bar) to play. Dates swap without flicker, and the neighbouring dates are preloaded.
- **Click** for the pixel value (to 0.1 K) in °C, °F and K, plus its QC flag and composite date range. **Hover** shows a live readout.
- **Units:** °C / °F.
- **Color scale:** *All dates* uses one fixed range so dates compare directly. *This date* stretches to that date's 2nd–98th percentile.
- **Hide lower-quality pixels** uses the VIIRS QC_Day MODLAND bits (0 = good).
- **Jump to study area** lists the areas found under `processed/*/01_reference/reference_grid.json`.
- **Date statistics** is a table view of each date's median, percentiles and good-QC share. Click a row to jump to that date.
- **The URL hash holds the view state**, so links can be shared. Example: `#d=20180712&area=king_county_wa&units=F&scale=date&qc=1&at=47.6062,-122.3321`. The `at` parameter opens the popup at a point.

## Online demo

**https://alpxnglow.github.io/urban-heat/** shows one mid-July composite per year, 2013–2021: 9 of the 415 dates, about 250 MB. The full tile set (~10 GB) is too large for GitHub, so it stays local.

The demo is published from the `gh-pages` branch, which contains only the built site. To rebuild it:

```powershell
.venv\Scripts\python -m pipeline.build_demo          # copies the site + chosen tiles to dist/ (gitignored)
.venv\Scripts\python serve.py --dir dist             # preview at http://127.0.0.1:8000
# then commit the contents of dist/ to the gh-pages branch and push it
```

Options: `--dates 20180712 20210101 …` to pick dates explicitly, or `--around 01-15` for mid-January instead. The script stops if a file exceeds 100 MB or the site exceeds GitHub Pages' 1 GB limit.

## How it works

| Step | Detail |
|---|---|
| Source | `viirs/<year>/LST_Day_1KM/*.tif`: uint16, K = raw × 0.02, nodata 0. Custom Albers (WGS84), 926.6 m. QC from `QC_Day/`. Year-end composites duplicated across year folders are deduplicated. |
| Reprojection | Web Mercator, zoom 8 (~611 m/px), exact nearest-neighbour. A per-pixel source index is computed once with PROJ and cached in `cache/`; every date is then a lookup, with no warp approximation. |
| Overviews | Zooms 7 → 3 are 2×2 means of valid pixels. QC at those zooms means "majority good". |
| Tiles | 256 px lossless WebP that stores **values, not colors**. R,G = uint16 value in 0.1 K steps (raw ÷ 5; VIIRS LST accuracy is ~1 K), B = QC good (255/0), A = data (255/0). The browser colors tiles, so units, scale and QC changes are instant and clicks need no server call. |
| Output | `web/tiles/lst_YYYYMMDD.pmtiles` (19–29 MB each, ~10.4 GB for all 415 dates; about 17 min with 6 workers), a stats sidecar `.json`, and `manifest.json`. All gitignored. |

Useful options for `make_tiles`:

- `--force` rebuilds dates that already exist. By default, existing dates are skipped, so an interrupted run can simply be restarted.
- `--quant 1` stores exact 0.02 K values instead of the default 0.1 K steps (`--quant 5`). Files are about 15% larger. All dates must share one setting; switching needs `--force`.
- `--format png` writes PNG tiles instead of WebP.
- `--manifest-only` rebuilds the manifest without touching any tiles.

### Verification

```powershell
.venv\Scripts\python -m pipeline.verify_tiles 20180712 --n 400
```

This compares random zoom-8 tile pixels with the source GeoTIFF: values (after the same 0.1 K rounding), nodata and QC flag. It expects exact matches.

## Layout

```
pipeline/   config.py, inventory.py, study_areas.py, make_tiles.py, verify_tiles.py, build_demo.py
web/        index.html, style.css, app.js, vendor/ (Leaflet 1.9.4, pmtiles 4.5.0)
serve.py    local range-capable server
```

Data, tiles, the cache and `.venv` are never committed (see `.gitignore`).

The basemap is Esri Light Gray Canvas, which needs an internet connection. The heat layer itself is fully local.

## License

The code in this repository is released under the [MIT License](LICENSE). The vendored libraries in `web/vendor/` keep their own licenses (Leaflet: BSD-2-Clause, pmtiles: BSD-3-Clause; see the LICENSE file in each folder). The VIIRS source data is not part of this repository.
