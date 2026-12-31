"""One-off move of European streams' files from {root}/raw/… to {root}/eu/<nation>/raw/…
(decision 29 Dec 2026: every European stream lives under eu/<nation>).

`feedcase eu-move --config <toml> [--from-year 2016] [--dry-run]` walks raw/{hour01,day,month}
from --from-year on, and moves every file whose prefix belongs to a stream of the [eu] table
(rename on the same file system). If the destination already exists (written by a cycle after
the switch), only the stations missing there are added (the newer file wins), then the old
file is removed. Writes a report to {root}/run/eu_move_<time>.txt. Never touches other files.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
from collections import Counter
from pathlib import Path

from . import storage
from .stationfile import read_station_file, update_station_file

log = logging.getLogger("feedcase.eumove")


def eu_move(cfg, from_year: int = 2000, dry_run: bool = False) -> Counter:
    root = Path(cfg.paths["root"])
    prefixes = {pre: p for p, pre in cfg.providers.items() if cfg.nation(p)}
    stats = Counter()
    lines = []
    for kind in ("hour01", "day", "month"):
        base = root / "raw" / kind
        if not base.is_dir():
            continue
        for ydir in sorted(base.iterdir()):
            if not ydir.name.isdigit() or int(ydir.name) < from_year:
                continue
            for dirpath, _dirs, files in os.walk(ydir):
                for name in files:
                    pre = next((x for x in prefixes if name.startswith(x + "_")), None)
                    if pre is None:
                        continue
                    src = Path(dirpath) / name
                    rel = src.relative_to(root / "raw")
                    dst = root / "eu" / cfg.nation(prefixes[pre]) / "raw" / rel
                    if storage.exists(dst):
                        stats[f"{pre} merged"] += 1
                        if not dry_run:
                            have = {r.sourceId for r in read_station_file(dst)}
                            extra = [r for r in read_station_file(src) if r.sourceId not in have]
                            if extra:
                                update_station_file(dst, extra)
                            src.unlink()
                    else:
                        stats[f"{pre} moved"] += 1
                        if not dry_run:
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            os.rename(src, dst)
                    if len(lines) < 20:
                        lines.append(f"{src} -> {dst}")
    report = root / "run" / f"eu_move_{dt.datetime.now(dt.timezone.utc):%Y%m%dT%H%M%S}{'_dry' if dry_run else ''}.txt"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("\n".join([f"{k}: {v}" for k, v in sorted(stats.items())] + ["", "first files:"] + lines) + "\n")
    log.info("eu-move %s: %s (report %s)", "dry run" if dry_run else "done", dict(stats), report)
    return stats
