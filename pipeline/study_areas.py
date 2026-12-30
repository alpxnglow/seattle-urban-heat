"""Read study-area bounding boxes from processed/<area>/01_reference/reference_grid.json."""
from __future__ import annotations

import json
from pathlib import Path

from .config import PROCESSED_DIR

# Display names for folder slugs whose title-cased form reads poorly.
_NAME_OVERRIDES = {
    "ny_10024": "New York 10024",
    "ny_10025": "New York 10025",
}


def _pretty(slug: str) -> str:
    if slug in _NAME_OVERRIDES:
        return _NAME_OVERRIDES[slug]
    words = slug.split("_")
    if len(words) > 1 and len(words[-1]) == 2:      # trailing state code
        return " ".join(w.capitalize() for w in words[:-1]) + ", " + words[-1].upper()
    return " ".join(w.capitalize() for w in words)


def load_study_areas(processed_dir: Path = PROCESSED_DIR) -> list[dict]:
    areas = []
    for ref in sorted(processed_dir.glob("*/01_reference/reference_grid.json")):
        slug = ref.parent.parent.name
        try:
            bbox = json.loads(ref.read_text())["aoi_wgs84"]   # [w, s, e, n]
        except (KeyError, ValueError):
            continue
        areas.append({"id": slug, "name": _pretty(slug), "bbox": [float(v) for v in bbox]})
    return areas


if __name__ == "__main__":
    for a in load_study_areas():
        print(a)
