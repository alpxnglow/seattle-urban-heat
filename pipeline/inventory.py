"""Find VIIRS LST + QC GeoTIFF pairs, one per unique composite date."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import VIIRS_DIR

_DATE_RE = re.compile(r"_(\d{8})T\d{6}_")


@dataclass(frozen=True)
class Composite:
    date: str   # YYYYMMDD (composite start)
    lst: Path
    qc: Path


def find_composites(viirs_dir: Path = VIIRS_DIR) -> list[Composite]:
    """Return composites sorted by date.

    Year-end composites appear in two year folders as identical copies; the
    first one found (sorted by path) is kept.
    """
    found: dict[str, Composite] = {}
    for lst in sorted(viirs_dir.glob("*/LST_Day_1KM/*.tif")):
        m = _DATE_RE.search(lst.name)
        if not m:
            continue
        date = m.group(1)
        if date in found:
            continue
        qc = lst.parent.parent / "QC_Day" / lst.name.replace("_LST_Day_1KM_", "_QC_Day_")
        if not qc.exists():
            raise FileNotFoundError(f"Missing QC file for {lst}")
        found[date] = Composite(date, lst, qc)
    return [found[d] for d in sorted(found)]


if __name__ == "__main__":
    comps = find_composites()
    print(f"{len(comps)} unique dates: {comps[0].date} .. {comps[-1].date}")
