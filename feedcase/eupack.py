"""Pack closed periods of the European streams into zip files (decided 31 Dec 2026, docs/archive.md).

Names and reading: feedcase/storage.py. Hourly files: one zip per month, from the 10th of the next month
(`hourly_after_days`: eu_catchup rewrites 72 h, late UK files come within ~7 days). Daily files: one zip per year,
from 10 February (`daily_after_days` after 1 January: the monthly cycle still reads the daily files of December).
A period with a file written in the last `quiet_hours` is left for the next run (a back-fill is working on it).

A zip is written as <name>.zip.part, every member is read back and compared (sha256) with the file it came
from, then it is renamed. Packing again only happens when a loose file is new or changed; members without a loose
file are kept.

THE LOOSE FILES ARE KEPT. Removing them needs both `[eu_pack] allow_remove = true` and `--remove-loose`; a loose
file is removed only if the zip on disk holds exactly the same bytes, under the lock of the cycles that write it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, ConfigError
from .storage import NEVER, YEARLY, zip_path

log = logging.getLogger("feedcase.eupack")
# a file written shortly before the packing started counts as changed (clocks of the nodes)
CLOCK_MARGIN = 600


@dataclass(frozen=True)
class Period:
    nation: str
    kind: str
    year: int
    month: int | None          # None: a whole year
    base: Path                 # .../eu/<nation>/raw/<kind>

    @property
    def zip(self) -> Path:
        return zip_path(self.base, self.nation, self.kind, self.year, self.month)

    @property
    def folder(self) -> Path:
        y = self.base / f"{self.year:04d}"
        return y if self.month is None else y / f"{self.month:02d}"

    def end(self) -> dt.date:
        """First day after the period."""
        if self.month is None or self.month == 12:
            return dt.date(self.year + 1, 1, 1)
        return dt.date(self.year, self.month + 1, 1)

    def __str__(self) -> str:
        return f"{self.nation} {self.kind} {self.year:04d}" + (f"-{self.month:02d}" if self.month else "")


@dataclass
class Result:
    period: Period
    status: str                # packed, up to date, would pack, not closed, busy, FAIL, checked, removed, unpacked
    files: int = 0
    loose_bytes: int = 0
    zip_bytes: int = 0
    seconds: float = 0.0
    note: str = ""
    problems: list = field(default_factory=list)

    def line(self) -> str:
        t = f"{self.period}: {self.status}, {self.files} files"
        if self.zip_bytes:
            t += f", {self.loose_bytes / 1e6:.1f} MB loose, {self.zip_bytes / 1e6:.1f} MB zip"
        return t + f", {self.seconds:.0f} s" + (f" ({self.note})" if self.note else "")


def loose_files(p: Period) -> dict[str, Path]:
    """{member name: path} of the loose station files of a period."""
    out = {}
    for d, dirs, files in os.walk(p.folder):
        dirs.sort()
        rel = Path(d).relative_to(p.base).as_posix()
        if not re.fullmatch(r"\d{4}/\d\d/\d\d", rel):
            continue
        for n in files:
            if n.endswith(".txt"):
                out[f"{rel}/{n}"] = Path(d) / n
    return out


def periods(cfg: Config, nations=None, kinds=None, y0: int = 0, y1: int = 9999) -> list[Period]:
    """Every period with a folder or a zip under {root}/eu, oldest first."""
    eu = Path(cfg.paths["root"]) / "eu"
    known = sorted(set((cfg.sections.get("eu") or {}).values()))
    bad = [n for n in nations or [] if n not in known]
    if bad:
        raise ConfigError(f"unknown nation {', '.join(bad)} (one of {', '.join(known)})")
    out = set()
    for nation in nations or known:
        raw = eu / nation / "raw"
        for base in sorted(raw.iterdir()) if raw.is_dir() else []:
            kind = base.name
            if not base.is_dir() or kind in NEVER or (kinds and kind not in kinds):
                continue
            for x in base.iterdir():
                if kind in YEARLY:
                    m = re.fullmatch(rf"(?:{nation}_{kind}_)?(\d{{4}})(?:\.zip)?", x.name)
                    if m and y0 <= int(m[1]) <= y1:
                        out.add(Period(nation, kind, int(m[1]), None, base))
                elif re.fullmatch(r"\d{4}", x.name) and y0 <= int(x.name) <= y1 and x.is_dir():
                    for y in x.iterdir():
                        m = re.fullmatch(rf"(?:{nation}_{kind}_\d{{4}})?(\d\d)(?:\.zip)?", y.name)
                        if m:
                            out.add(Period(nation, kind, int(x.name), int(m[1]), base))
    return sorted(out, key=lambda p: (p.nation, p.kind, p.year, p.month or 0))


def is_closed(cfg: Config, p: Period, today: dt.date) -> bool:
    key, days = ("daily_after_days", 40) if p.kind in YEARLY else ("hourly_after_days", 9)
    return today >= p.end() + dt.timedelta(days=int(cfg.get("eu_pack", key, days)))


def _contents(path: Path) -> dict[str, zipfile.ZipInfo]:
    if not path.exists():
        return {}
    with zipfile.ZipFile(path) as z:
        return {i.filename: i for i in z.infolist()}


def pack(cfg: Config, p: Period, today: dt.date, dry_run: bool = False, force: bool = False) -> Result:
    """Write (or refresh) the zip of one period. Never touches the loose files."""
    t0, now = time.monotonic(), time.time()
    if not is_closed(cfg, p, today):
        return Result(p, "not closed")
    loose = loose_files(p)
    old = _contents(p.zip)
    if not loose:
        return Result(p, "up to date", len(old), note="no loose files")
    stats = {n: f.stat() for n, f in loose.items()}
    newest = max(s.st_mtime for s in stats.values())
    size = sum(s.st_size for s in stats.values())
    if old:
        made = p.zip.stat().st_mtime
        if all(n in old and s.st_size == old[n].file_size and s.st_mtime < made for n, s in stats.items()):
            return Result(p, "up to date", len(old), size, p.zip.stat().st_size, time.monotonic() - t0)
    quiet = float(cfg.get("eu_pack", "quiet_hours", 24)) * 3600
    if not force and now - newest < quiet:
        return Result(p, "busy", len(loose), note=f"a file was written {(now - newest) / 3600:.1f} h ago")
    if dry_run:
        return Result(p, "would pack", len(set(old) | set(loose)), size)

    part = p.zip.with_name(p.zip.name + ".part")
    digest = {}
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            before = zipfile.ZipFile(p.zip) if old else None
            try:
                for n in sorted(set(old) | set(loose)):
                    if n in loose:
                        data = loose[n].read_bytes()
                        stamp = time.gmtime(max(stats[n].st_mtime, 315532800))[:6]    # zip: from 1980
                    else:
                        data, stamp = before.read(n), old[n].date_time
                    info = zipfile.ZipInfo(n, stamp)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o644 << 16
                    z.writestr(info, data)
                    digest[n] = hashlib.sha256(data).digest()
            finally:
                if before is not None:
                    before.close()
        with zipfile.ZipFile(part) as z:
            if sorted(z.namelist()) != sorted(digest):
                raise OSError("the zip does not hold the expected files")
            for n, d in digest.items():
                if hashlib.sha256(z.read(n)).digest() != d:
                    raise OSError(f"{n} differs after writing")
        if not os.environ.get("FEEDCASE_TEST_NO_FSYNC"):
            with open(part, "rb+") as f:
                os.fsync(f.fileno())
        # dated before the first file was read: anything written during the packing counts as newer
        os.utime(part, (now - CLOCK_MARGIN, now - CLOCK_MARGIN))
        os.replace(part, p.zip)
    finally:
        part.unlink(missing_ok=True)
    return Result(p, "packed", len(digest), size, p.zip.stat().st_size, time.monotonic() - t0)


def check(p: Period) -> Result:
    """Compare every loose file with the zip, byte by byte."""
    t0 = time.monotonic()
    loose = loose_files(p)
    if not p.zip.exists():
        return Result(p, "no zip", len(loose))
    res = Result(p, "checked", len(loose))
    with zipfile.ZipFile(p.zip) as z:
        names = set(z.namelist())
        for n, f in loose.items():
            if n not in names:
                res.problems.append(f"{n}: not in the zip")
            elif z.read(n) != f.read_bytes():
                res.problems.append(f"{n}: differs")
        res.note = f"{len(names)} in the zip, {len(res.problems)} loose files new or different"
    res.seconds = time.monotonic() - t0
    return res


def lock_group(cfg: Config, nation: str) -> str:
    """Lock group of the cycles that write a nation's files (feedcase/cycle.py)."""
    from .cycle import IT_WATCH
    return "it" if nation in {cfg.nation(s) for s in IT_WATCH} else "eu"


def remove_loose(cfg: Config, p: Period, today: dt.date) -> Result:
    """Remove the loose files that the zip holds with the same bytes, then the empty folders."""
    from .cycle import Lock
    if cfg.get("eu_pack", "allow_remove", False) is not True:
        raise ConfigError("removing loose files is switched off ([eu_pack] allow_remove = false)")
    if not is_closed(cfg, p, today) or not p.zip.exists():
        return Result(p, "not closed" if p.zip.exists() else "no zip")
    t0, n_removed, kept = time.monotonic(), 0, 0
    with Lock(cfg, lock_group(cfg, p.nation), float(cfg.get("cycle", "lock_stale_minutes", 75))):
        with zipfile.ZipFile(p.zip) as z:
            names = set(z.namelist())
            for n, f in loose_files(p).items():
                if n in names and z.read(n) == f.read_bytes():
                    f.unlink()
                    n_removed += 1
                else:
                    kept += 1
        for d, _dirs, _files in sorted(os.walk(p.folder), reverse=True):
            try:
                os.rmdir(d)
            except OSError:            # not empty
                pass
    return Result(p, "removed", n_removed, seconds=time.monotonic() - t0,
                  note=f"{kept} loose files kept: new or different" if kept else "")


def unpack(p: Period) -> Result:
    """Write the packed files back as loose files; an existing loose file is never replaced."""
    t0, n_new = time.monotonic(), 0
    if not p.zip.exists():
        return Result(p, "no zip")
    with zipfile.ZipFile(p.zip) as z:
        for info in z.infolist():
            if not re.fullmatch(r"\d{4}/\d\d/\d\d/[^/]+\.txt", info.filename):
                continue
            f = p.base / info.filename
            if f.exists():
                continue
            f.parent.mkdir(parents=True, exist_ok=True)
            part = f.with_name(f.name + ".part")
            part.write_bytes(z.read(info))
            os.replace(part, f)
            n_new += 1
    return Result(p, "unpacked", n_new, seconds=time.monotonic() - t0)
