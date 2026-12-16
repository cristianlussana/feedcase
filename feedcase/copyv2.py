"""Copy CASE v2 files into CASE v3 (history before CASE v3 started).

For every day of the period and each kind (hour01, day), every CASE v2 file of the chosen
providers (frost_Norway, fmi_Finland, smhi_Sweden; never ecad_* or other files) is copied
to the CASE v3 folder of the same day, **only if CASE v3 has no file of that name**: what
CASE v3 wrote itself (from 11 Dec 2026; SMHI 2026 from the archive) is never replaced.
CASE v2 is only read. Each copy is read and written in plain Python (no sendfile: on
Lustre a fast kernel copy came out short once, 16 Dec 2026), checked byte for byte against
the original, then renamed from `<name>.part`; the modification time is kept. A file that
fails twice is skipped, listed in failed.txt and counted; the run goes on. The names copied are listed per year in
`{root}/copyv2/<run>/copied_<YYYY>.txt` (which CASE v3 files come from CASE v2), with a
summary.json.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import shutil
import time
from collections import Counter, defaultdict
from pathlib import Path

from .config import Config, ConfigError

log = logging.getLogger("feedcase.copyv2")
KINDS = ("hour01", "day")


def _days(first: dt.date, last: dt.date):
    d = first
    while d <= last:
        yield d
        d += dt.timedelta(days=1)


def _copy_checked(src: Path, dst: Path, tries: int = 2) -> bool:
    """Plain read/write copy to dst.part, byte check, keep mtime, rename. False if it fails."""
    part = dst.with_name(dst.name + ".part")
    for _ in range(tries):
        try:
            data = src.read_bytes()
            if len(data) != src.stat().st_size:
                continue
            with open(part, "wb") as f:
                f.write(data)
            if part.read_bytes() != data:
                continue
            shutil.copystat(src, part)
            os.replace(part, dst)
            return True
        except OSError as exc:
            log.warning("copyv2: %s: %s", src, exc)
    if part.exists():
        part.unlink()
    return False


def copy_v2(cfg: Config, first: dt.date, last: dt.date, providers=None, kinds=KINDS,
            dry_run: bool = False) -> dict:
    v2 = Path(cfg.get("compare", "v2_root", "/lustre/storeB/project/metkl/senorge2/case/case_real_v2"))
    root = Path(cfg.paths["root"])
    if root == v2 or root.is_relative_to(v2) or v2.is_relative_to(root):
        raise ConfigError(f"CASE v3 root {root} and CASE v2 {v2} overlap")
    prefixes = {cfg.providers[p] for p in (providers or cfg.providers)}
    run = root / "copyv2" / dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S")
    counts = defaultdict(Counter)               # (year, kind, prefix) -> counts
    lists = {}
    t0 = time.monotonic()
    try:
        for d in _days(first, last):
            for kind in kinds:
                src = v2 / "raw" / kind / d.strftime("%Y/%m/%d")
                if not src.is_dir():
                    continue
                dst = cfg.folder(kind, d)
                if dst == v2 or dst.is_relative_to(v2):
                    raise ConfigError(f"{dst} is inside CASE v2: never written")
                have = set(os.listdir(dst)) if dst.is_dir() else set()
                for e in os.scandir(src):
                    name = e.name
                    if not name.endswith(".txt") or not e.is_file():
                        continue
                    prefix = next((p for p in prefixes if name.startswith(p + "_")), None)
                    key = (d.year, kind, prefix or "other")
                    if prefix is None:
                        counts[key]["not copied (other file)"] += 1
                        continue
                    if name in have:
                        counts[key]["in CASE v3 already"] += 1
                        continue
                    counts[key]["copied"] += 1
                    if dry_run:
                        continue
                    dst.mkdir(parents=True, exist_ok=True)
                    if not _copy_checked(Path(e.path), dst / name):
                        counts[key]["copied"] -= 1
                        counts[key]["failed"] += 1
                        run.mkdir(parents=True, exist_ok=True)
                        with open(run / "failed.txt", "a") as f:
                            f.write(f"{e.path}\n")
                        log.warning("copyv2: %s failed twice, skipped", e.path)
                        continue
                    if d.year not in lists:
                        run.mkdir(parents=True, exist_ok=True)
                        lists[d.year] = open(run / f"copied_{d.year}.txt", "a")
                    lists[d.year].write(f"{kind}/{d:%Y/%m/%d}/{name}\n")
            if d.month == 12 and d.day == 31 or d == last:
                n = sum(c["copied"] for k, c in counts.items() if k[0] == d.year)
                log.info("copyv2 %d: %d files %s (%.0f s)", d.year, n, "to copy" if dry_run else "copied",
                         time.monotonic() - t0)
    finally:
        for f in lists.values():
            f.close()
    summary = {"from": str(first), "to": str(last), "dry_run": dry_run, "v2": str(v2),
               "seconds": round(time.monotonic() - t0),
               "per_year": {f"{y} {k} {p}": dict(c) for (y, k, p), c in sorted(counts.items())}}
    tot = Counter()
    for c in counts.values():
        tot.update(c)
    summary["total"] = dict(tot)
    if not dry_run:
        run.mkdir(parents=True, exist_ok=True)
        (run / "summary.json").write_text(json.dumps(summary, indent=1))
    log.info("copyv2 %s..%s%s: %s", first, last, " (dry run)" if dry_run else "", dict(tot))
    return summary
