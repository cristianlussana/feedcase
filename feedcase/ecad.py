"""ECA&D daily series -> CASE day files (port of case_ecad_archive_by_date.R).

Input: an ECA&D folder (e.g. ECA/ECA_latest) with one sub-folder per element (TG, TX, TN,
RR), each with sources.txt, elements.txt, date_timestamp.txt and {EL}_SOUID<souid>.txt
(non-blended series; SOUID is the key).

Sources kept (as the R script): SOUID, LAT, LON, HGHT, CN and ELEID present; inside the
group's box (lon_min, lon_max, lat_min, lat_max; default 3, 35, 54, 72); CN in the
group's countries, or not in its excluded countries. Values with quality flag 0 only,
times `coeff` (0.1).

Output per day D (UTC date of the ECA&D value, as ECA&D labels it):
  ecad_{group}_{EL}_YYYYMMDD.txt       every source of the group (EL = TG, TX, TN, RR);
                                        written even without values (header only)
  ecad_{group}_{ELEID}_YYYYMMDD.txt    one file per ELEID (only with values; checks)
Lines `ECA<souid>;lon;lat;z;value` in the order of sources.txt; lon/lat from d:m:s
(deg + min/60 + sec/3600, as the R script, also for negative values) rounded to 6
decimals; z rounded; value rounded to 2 decimals; numbers as R prints them (15
significant digits, never scientific).

Files are built into a staging folder ([ecad] staging/<release>), compared with any day
tree (compare) and moved into CASE v3 with a backup of every replaced file (install).
Nothing is ever written under [compare] v2_root (CASE v2).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import re
import shutil
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import numpy as np

from .config import Config, ConfigError

log = logging.getLogger("feedcase.ecad")

HEADER = "sourceId;lon;lat;z;value\n"
MISSING = np.iinfo(np.int32).min
NAME = re.compile(r"^ecad_(?P<group>[A-Za-z]+)_(?P<el>[A-Z]+\d*)_(?P<d>\d{8})\.txt$")


class EcadError(RuntimeError):
    pass


# ----------------------------------------------------------------- numbers as R prints them
def r_num(x: float) -> str:
    """as.character(x) of R for the numbers written here (15 significant digits, fixed)."""
    if x != x:
        return "NA"
    if x == 0:
        return "0"
    s = f"{x:.15g}"
    if "e" in s or "E" in s:            # R with scipen = 999999999: fixed notation
        s = format(Decimal(s), "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".")
    return s


def r_round(x: float, digits: int) -> float:
    """round(x, digits) of R for the values here (no ties in practice: d:m:s / 3600)."""
    return round(x, digits)


def dms(text: str) -> float | None:
    """'+59:21:00' -> 59.35 as the R script (deg + min/60 + sec/3600, sign only on deg)."""
    a = text.strip().split(":")
    try:
        return float(a[0]) + float(a[1]) / 60 + float(a[2]) / 3600
    except (IndexError, ValueError):
        return None


# ----------------------------------------------------------------- metadata
@dataclass
class Source:
    souid: str
    cn: str
    lon: float
    lat: float
    z: float
    eleid: str


@dataclass
class Group:
    name: str
    countries: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    box: tuple[float, float, float, float] = (3, 35, 54, 72)

    def takes(self, s: Source) -> bool:
        if self.countries and s.cn not in self.countries:
            return False
        if self.exclude and s.cn in self.exclude:
            return False
        lo0, lo1, la0, la1 = self.box
        return lo0 <= s.lon <= lo1 and la0 <= s.lat <= la1


def read_sources(path: Path) -> list[Source]:
    """sources.txt (R: read.csv(skip = 22, strip.white = TRUE), ISO-8859-1)."""
    lines = path.read_text(encoding="latin-1").splitlines()
    out = []
    for line in lines[23:]:
        f = [x.strip() for x in line.split(",")]
        if len(f) < 7 or not f[0]:
            continue
        souid, _name, cn, lat, lon, hght, eleid = f[:7]
        if not souid.isdigit() or cn in ("", "NA") or eleid in ("", "NA"):
            continue
        la, lo = dms(lat), dms(lon)
        try:
            z = float(hght)
        except ValueError:
            continue
        if la is None or lo is None:
            continue
        out.append(Source(str(int(souid)), cn, lo, la, z, eleid))
    return out


def read_elements(path: Path) -> dict[str, str]:
    """elements.txt: ELEID -> description (fixed columns: ELEID 1-5, DESC 7-156, UNIT 158-)."""
    out = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="latin-1").splitlines():
        m = re.match(r"^\s*([A-Z]+\d+),", line)
        if m:
            desc = line[6:156] if len(line) > 157 else line[6:].rsplit(",", 1)[0]
            out[m.group(1)] = re.sub(r"\s+", " ", desc).strip()
    return out


def release_of(source_dir: Path, elements) -> str:
    """Release = 'File created on: DD-MM-YYYY' of date_timestamp.txt -> YYYYMMDD."""
    for el in elements:
        p = source_dir / el / "date_timestamp.txt"
        if p.exists():
            m = re.search(r"(\d\d)-(\d\d)-(\d{4})", p.read_text(encoding="latin-1"))
            if m:
                return f"{m.group(3)}{m.group(2)}{m.group(1)}"
    raise EcadError(f"{source_dir}: no date_timestamp.txt with 'File created on: DD-MM-YYYY'")


def read_series(path: Path, first: int, last: int) -> list[tuple[int, int]]:
    """(YYYYMMDD, value) with quality flag 0 between first and last (R: read.csv(skip = 18));
    the first value of a date wins (R: match())."""
    out, seen = [], set()
    with open(path, encoding="latin-1") as f:
        for line in f:
            parts = line.split(",")
            if len(parts) < 5:
                continue
            d = parts[2].strip()
            if len(d) != 8 or not d.isdigit():
                continue
            di = int(d)
            if di < first or di > last or di in seen:
                continue
            try:
                q = int(parts[4])
                v = int(parts[3])
            except ValueError:
                continue
            if q != 0:
                continue
            seen.add(di)
            out.append((di, v))
    return out


# ----------------------------------------------------------------- settings
def groups_from(cfg: Config) -> list[Group]:
    gl = cfg.get("ecad", "groups", None) or [
        {"name": "Norway", "countries": ["NO"]}, {"name": "Sweden", "countries": ["SE"]},
        {"name": "Finland", "countries": ["FI"]}, {"name": "others", "exclude": ["NO", "SE", "FI"]}]
    default_box = tuple(cfg.get("ecad", "box", [3, 35, 54, 72]))
    return [Group(g["name"], list(g.get("countries", [])), list(g.get("exclude", [])),
                  tuple(g.get("box", default_box))) for g in gl]


def ecad_path(cfg: Config, key: str, default: str) -> Path:
    p = Path(cfg.get("ecad", key, default))
    v2 = Path(cfg.get("compare", "v2_root", "/lustre/storeB/project/metkl/senorge2/case/case_real_v2"))
    if p == v2 or p.is_relative_to(v2):
        raise ConfigError(f"[ecad] {key} = {p} is inside CASE v2 ({v2}): never written")
    return p


def check_eleids(cfg: Config, el: str, sources: list[Source], descriptions: dict[str, str]) -> list[str]:
    """Guard: every ELEID used must be in [ecad.eleids] with the same description as in
    elements.txt. Returns the problems (empty = fine)."""
    known = cfg.get("ecad", "eleids", {}) or {}
    problems = []
    for e in sorted({s.eleid for s in sources}):
        desc = descriptions.get(e)
        if e not in known:
            problems.append(f"{el}: ELEID {e} not in [ecad.eleids] ({desc or 'not in elements.txt'})")
        elif desc is not None and re.sub(r"\s+", " ", known[e]).strip() != desc:
            problems.append(f"{el}: ELEID {e} description changed: config {known[e]!r}, elements.txt {desc!r}")
    return problems


# ----------------------------------------------------------------- build
def days(first: dt.date, last: dt.date):
    d = first
    while d <= last:
        yield d
        d += dt.timedelta(days=1)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "w", newline="") as f:
        f.write(text)
    os.replace(tmp, path)


def build(cfg: Config, first: dt.date, last: dt.date, elements=None, source_dir: str | None = None,
          accept_new: bool = False, release: str | None = None) -> dict:
    """Build the ECA&D day files of first..last into staging/<release>; returns a summary."""
    src = Path(source_dir or cfg.get("ecad", "source", "/lustre/storeB/project/metkl/senorge2/ECA/ECA_latest"))
    elements = list(elements or cfg.get("ecad", "elements", ["TG", "TX", "TN", "RR"]))
    coeff = Decimal(str(cfg.get("ecad", "coeff", 0.1)))
    release = release or release_of(src, elements)
    stage = ecad_path(cfg, "staging", "{root}/ecad/staging") / release
    groups = groups_from(cfg)
    d0, d1 = int(first.strftime("%Y%m%d")), int(last.strftime("%Y%m%d"))
    dates = list(days(first, last))
    idx = {int(d.strftime("%Y%m%d")): i for i, d in enumerate(dates)}
    summary = {"release": release, "source": str(src.resolve()), "from": str(first), "to": str(last),
               "elements": {}, "groups": [g.name for g in groups]}
    problems = []
    plan = {}
    for el in elements:
        sources = read_sources(src / el / "sources.txt")
        per_group = {g.name: [s for s in sources if g.takes(s)] for g in groups}
        used = [s for s in sources if any(g.takes(s) for g in groups)]
        problems += check_eleids(cfg, el, used, read_elements(src / el / "elements.txt"))
        plan[el] = (sources, per_group, used)
    if problems and not accept_new:
        raise EcadError("ELEID guard:\n  " + "\n  ".join(problems)
                        + "\n(add them to [ecad.eleids] after checking, or use --accept-new)")
    for p in problems:
        log.warning("%s", p)
    for el in elements:
        t0 = time.monotonic()
        sources, per_group, used = plan[el]
        col = {s.souid: k for k, s in enumerate(used)}
        values = np.full((len(dates), len(used)), MISSING, dtype=np.int32)
        nfiles = 0
        for k, s in enumerate(used):
            p = src / el / f"{el}_SOUID{s.souid}.txt"
            if not p.exists():
                continue
            nfiles += 1
            for di, v in read_series(p, d0, d1):
                values[idx[di], k] = v
            if (k + 1) % 500 == 0:
                log.info("ecad %s: %d/%d sources read", el, k + 1, len(used))
        # metadata strings once per source
        meta = {s.souid: f"ECA{s.souid};{r_num(r_round(s.lon, 6))};{r_num(r_round(s.lat, 6))};"
                         f"{r_num(round(s.z))};" for s in used}
        written = Counter()
        for i, d in enumerate(dates):
            folder = stage / "raw" / "day" / d.strftime("%Y/%m/%d")
            # remove files of an earlier build of this release and date (this element)
            if folder.is_dir():
                for old in folder.glob(f"ecad_*_{el}*_{d:%Y%m%d}.txt"):
                    m = NAME.match(old.name)
                    if m and m.group("el")[:2] == el:
                        old.unlink()
            for g in groups:
                gs = per_group[g.name]
                if not gs:
                    continue
                rows = defaultdict(list)
                merged = []
                for s in gs:
                    v = values[i, col[s.souid]]
                    if v == MISSING:
                        continue
                    line = meta[s.souid] + _value(int(v), coeff)
                    merged.append(line)
                    rows[s.eleid].append(line)
                # merged file: element name = first 2 letters of the first ELEID of the group
                name = gs[0].eleid[:2]
                _write(folder / f"ecad_{g.name}_{name}_{d:%Y%m%d}.txt",
                       HEADER + "".join(l + "\n" for l in merged))
                written["merged"] += 1
                for e in dict.fromkeys(s.eleid for s in gs):        # order of appearance
                    if rows.get(e):
                        _write(folder / f"ecad_{g.name}_{e}_{d:%Y%m%d}.txt",
                               HEADER + "".join(l + "\n" for l in rows[e]))
                        written["split"] += 1
        summary["elements"][el] = {
            "sources": {g.name: len(per_group[g.name]) for g in groups},
            "files_read": nfiles, "values": int((values != MISSING).sum()),
            "merged_files": written["merged"], "split_files": written["split"],
            "eleids": dict(Counter(s.eleid for s in used)),
            "seconds": round(time.monotonic() - t0)}
        log.info("ecad %s %s..%s: %d sources, %d values, %d + %d files (%.0f s)", el, first, last,
                 len(used), summary["elements"][el]["values"], written["merged"], written["split"],
                 time.monotonic() - t0)
        del values
    summary["eleid_warnings"] = problems
    man = stage / "manifest.json"
    old = json.loads(man.read_text()) if man.exists() else {"builds": []}
    old["release"] = release
    old["builds"].append(summary)
    _write(man, json.dumps(old, indent=1))
    return summary


def _value(v: int, coeff: Decimal) -> str:
    """round(v * coeff, 2) as R prints it, computed exactly."""
    x = (Decimal(v) * coeff).quantize(Decimal("0.01"))
    s = format(x.normalize(), "f")
    return "0" if s in ("-0", "0", "-0.00") else s


# ----------------------------------------------------------------- compare
def compare(cfg: Config, release: str, ref_day: str, first: dt.date, last: dt.date,
            out: Path | None = None, max_list: int = 50) -> dict:
    """Compare the staged ECA&D files with the ecad_* files of another day tree (e.g. CASE v2
    raw/day, read only). Writes a report (never into CASE v2)."""
    stage = ecad_path(cfg, "staging", "{root}/ecad/staging") / release / "raw" / "day"
    ref = Path(ref_day)
    out = out or ecad_path(cfg, "reports", "{root}/ecad/reports")
    out.mkdir(parents=True, exist_ok=True)
    c = Counter()
    examples = defaultdict(list)
    for d in days(first, last):
        sub = d.strftime("%Y/%m/%d")
        a = {p.name: p for p in (stage / sub).glob("ecad_*.txt")} if (stage / sub).is_dir() else {}
        b = {p.name: p for p in (ref / sub).glob("ecad_*.txt")} if (ref / sub).is_dir() else {}
        for name in sorted(a.keys() | b.keys()):
            if name not in b:
                c["only_staging"] += 1
                if len(examples["only_staging"]) < max_list:
                    examples["only_staging"].append(f"{sub}/{name}")
                continue
            if name not in a:
                c["only_ref"] += 1
                if len(examples["only_ref"]) < max_list:
                    examples["only_ref"].append(f"{sub}/{name}")
                continue
            ta, tb = a[name].read_bytes(), b[name].read_bytes()
            if ta == tb:
                c["identical"] += 1
                continue
            c["different"] += 1
            la = dict(_lines(ta)); lb = dict(_lines(tb))
            c["lines_only_staging"] += len(la.keys() - lb.keys())
            c["lines_only_ref"] += len(lb.keys() - la.keys())
            diff = [k for k in la.keys() & lb.keys() if la[k] != lb[k]]
            c["lines_changed"] += len(diff)
            if list(la) != [k for k in lb if k in la] and not diff and la.keys() == lb.keys():
                c["order_only"] += 1
            if len(examples["different"]) < max_list:
                k = diff[0] if diff else ""
                examples["different"].append(
                    f"{sub}/{name}: +{len(la.keys() - lb.keys())} -{len(lb.keys() - la.keys())} "
                    f"changed {len(diff)}" + (f" e.g. {k}: ref {lb[k]} staging {la[k]}" if k else ""))
    report = {"release": release, "ref": str(ref), "from": str(first), "to": str(last),
              "counts": dict(c), "examples": dict(examples)}
    name = f"compare_{release}_{first:%Y%m%d}_{last:%Y%m%d}"
    _write(out / f"{name}.json", json.dumps(report, indent=1))
    txt = [f"ECA&D staging {release} vs {ref}, {first}..{last}"]
    txt += [f"  {k}: {v}" for k, v in sorted(c.items())]
    for k, v in examples.items():
        txt.append(f"{k} (first {len(v)}):")
        txt += [f"  {x}" for x in v]
    _write(out / f"{name}.txt", "\n".join(txt) + "\n")
    return report


def _lines(data: bytes):
    for line in data.decode("latin-1").splitlines()[1:]:
        k, _, rest = line.partition(";")
        yield k, rest


# ----------------------------------------------------------------- install
def install(cfg: Config, release: str, dry_run: bool = False) -> dict:
    """Move the staged files of a release into the CASE v3 day folders. Every file replaced,
    and every installed ecad_* file of the staged dates and elements that the release no
    longer has, is moved to backup/<release> first. The staging copy is consumed.
    Only builds not yet installed are used (manifest), and a date is touched only for the
    elements that have staged files that day: an empty staging folder (already installed)
    never removes anything."""
    stage_root = ecad_path(cfg, "staging", "{root}/ecad/staging") / release
    man = json.loads((stage_root / "manifest.json").read_text())
    backup = ecad_path(cfg, "backup", "{root}/ecad/backup") / release
    v2 = Path(cfg.get("compare", "v2_root", "/lustre/storeB/project/metkl/senorge2/case/case_real_v2"))
    c = Counter()
    staged_days = set()
    todo = [b for b in man["builds"] if not b.get("installed")]
    for b in todo:
        for d in days(dt.date.fromisoformat(b["from"]), dt.date.fromisoformat(b["to"])):
            for el in b["elements"]:
                staged_days.add((d, el))
    for d in sorted({d for d, _ in staged_days}):
        src = stage_root / "raw" / "day" / d.strftime("%Y/%m/%d")
        dst = cfg.folder("day", d)
        if dst == v2 or dst.is_relative_to(v2):
            raise ConfigError(f"day folder {dst} is inside CASE v2: never written")
        new = {p.name: p for p in src.glob("ecad_*.txt")} if src.is_dir() else {}
        if not new:                                         # nothing staged (e.g. installed before)
            c["dates_without_staged_files"] += 1
            continue
        els = {m.group("el")[:2] for n in new if (m := NAME.match(n))}
        cur = {p.name: p for p in dst.glob("ecad_*.txt")} if dst.is_dir() else {}
        cur = {n: p for n, p in cur.items() if (m := NAME.match(n)) and m.group("el")[:2] in els}
        bdir = backup / "raw" / "day" / d.strftime("%Y/%m/%d")
        for n in sorted(cur.keys() - new.keys()):          # no longer in the release
            c["removed"] += 1
            if not dry_run:
                bdir.mkdir(parents=True, exist_ok=True)
                os.replace(cur[n], bdir / n)
        for n, p in sorted(new.items()):
            if n in cur:
                if cur[n].read_bytes() == p.read_bytes():
                    c["unchanged"] += 1
                    if not dry_run:
                        p.unlink()
                    continue
                c["replaced"] += 1
                if not dry_run:
                    bdir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(cur[n], bdir / n)
            else:
                c["added"] += 1
            if not dry_run:
                dst.mkdir(parents=True, exist_ok=True)
                os.replace(p, dst / n)
    if not dry_run:
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        for b in todo:
            b["installed"] = now
        _write(stage_root / "manifest.json", json.dumps(man, indent=1))
        rec = backup / "install.json"
        rec.parent.mkdir(parents=True, exist_ok=True)
        hist = json.loads(rec.read_text()) if rec.exists() else []
        hist.append({"time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                     "counts": dict(c)})
        _write(rec, json.dumps(hist, indent=1))
    log.info("ecad install %s%s: %s", release, " (dry run)" if dry_run else "", dict(c))
    return dict(c)
