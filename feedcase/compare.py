"""CASE v2 / CASE v3 comparison (feedcase compare).

For a day D, every station file with the same name under CASE v2 and CASE v3
(raw/hour01/D and raw/day/D) is compared:
- stations in both, only in CASE v2, only in CASE v3;
- values that differ (count, max |diff|), coordinates or z that differ;
- every CASE v2 station missing in CASE v3 gets a reason:
  file_missing_v3   the CASE v3 file does not exist (yet)
  sefi_in_frost     Swedish/Finnish station in a CASE v2 Frost file (Frost v1 has none;
                    CASE v3 gets them from FMI/SMHI)
  known_frost       on the list of stations Frost v1 does not have ([compare.known_missing]:
                    one list per element, key "all" for every element; a plain list
                    = every element)
  unknown           to look at
Outputs (in [compare] out, default {root}/compare/%Y/%m):
  compare_<D>.csv          one row per file
  missing_<D>.csv          one row per missing CASE v2 station and file
  values_<D>.csv           the largest value differences (per file, up to `max_values`)
  compare_<D>.txt          short summary per provider and element
Files that exist in CASE v3 only are counted (new products), not listed one by one.
Only the providers CASE v3 makes are compared (frost_Norway, fmi_Finland, smhi_Sweden);
other CASE v2 files (ecad_*, ...) are skipped. The CSV files have plain \n line ends.
`feedcase compare --explain` then asks Frost v1 about the `unknown` stations
(feedcase/explain.py).
"""

from __future__ import annotations

import csv
import datetime as dt
import logging
import re
from collections import Counter, defaultdict
from pathlib import Path

from .stationfile import read_station_file

log = logging.getLogger("feedcase.compare")

NAME = re.compile(r"^(?P<prefix>[a-z]+_[A-Za-z]+)_(?P<el>.+)_(?P<stamp>\d{8}(\d{2})?)\.txt$")
PROVIDER = {"frost_Norway": "frost", "fmi_Finland": "fmi", "smhi_Sweden": "smhi"}


def _num(x: str):
    try:
        return float(x)
    except ValueError:
        return None


def station_number(source_id: str) -> int | None:
    m = re.match(r"^METSN(\d+):", source_id)
    return int(m.group(1)) if m else None


def known_table(value) -> dict[str, set[int]]:
    """[compare] known_missing: a list (every element) or a table element -> list."""
    if value is None:
        return {}
    if isinstance(value, dict):
        return {str(k): {int(x) for x in v} for k, v in value.items()}
    return {"all": {int(x) for x in value}}


def reason_missing(provider: str, source_id: str, known, element: str | None = None) -> str:
    if not isinstance(known, dict):
        known = known_table(known)
    if provider == "frost":
        n = station_number(source_id)
        if n is not None and n >= 100000:
            return "sefi_in_frost"
        if n is not None and (n in known.get("all", ()) or n in known.get(element or "", ())):
            return "known_frost"
    return "unknown"


def compare_file(p2: Path, p3: Path):
    """(stats dict, missing source ids, value differences [(id, v2, v3, |d|)])."""
    r2 = {r.sourceId: r for r in read_station_file(p2)}
    r3 = {r.sourceId: r for r in read_station_file(p3)}
    both = r2.keys() & r3.keys()
    vdiff, meta = [], 0
    for k in both:
        a, b = r2[k], r3[k]
        if a.value != b.value:
            x, y = _num(a.value), _num(b.value)
            d = abs(x - y) if x is not None and y is not None else float("inf")
            if d > 1e-9:
                vdiff.append((k, a.value, b.value, d))
        for u, v in ((a.lon, b.lon), (a.lat, b.lat)):
            x, y = _num(u), _num(v)
            if x is None or y is None or abs(x - y) > 1e-5:
                meta += 1
                break
        else:
            if a.z != b.z:
                meta += 1
    stats = {"both": len(both), "only_v2": len(r2.keys() - r3.keys()),
             "only_v3": len(r3.keys() - r2.keys()), "val_diff": len(vdiff),
             "max_abs_diff": max((d for *_, d in vdiff if d != float("inf")), default=0.0),
             "meta_diff": meta}
    return stats, sorted(r2.keys() - r3.keys()), sorted(vdiff, key=lambda x: -x[3])


def compare_day(cfg, day: dt.date) -> dict:
    """Compare CASE v2 and CASE v3 for one day; write the outputs; return the summary counts."""
    v2root = Path(cfg.get("compare", "v2_root", "/lustre/storeB/project/metkl/senorge2/case/case_real_v2"))
    v3root = Path(cfg.paths["root"])
    known = known_table(cfg.get("compare", "known_missing", []))
    max_values = int(cfg.get("compare", "max_values", 20))
    out = Path(day.strftime(cfg.get("compare", "out", "{root}/compare/%Y/%m")))
    if out.is_relative_to(v2root):
        raise ValueError(f"compare output {out} is inside CASE v2 ({v2root}): refused")
    rows, missing, values = [], [], []
    only_v3_files = Counter()
    summary = defaultdict(Counter)
    for kind in ("hour01", "day"):
        sub = day.strftime("%Y/%m/%d")
        d2, d3 = v2root / "raw" / kind / sub, v3root / "raw" / kind / sub
        names2 = {p.name for p in d2.glob("*.txt")} if d2.is_dir() else set()
        names3 = {p.name for p in d3.glob("*.txt")} if d3.is_dir() else set()
        for name in sorted(names2 | names3):
            m = NAME.match(name)
            if not m or m.group("prefix") not in PROVIDER:
                continue
            prov = PROVIDER[m.group("prefix")]
            el = m.group("el")
            key = (prov, kind, el)
            if name not in names2:
                only_v3_files[key] += 1
                continue
            if name not in names3:
                try:
                    ids = [r.sourceId for r in read_station_file(d2 / name)]
                except (OSError, ValueError) as exc:
                    log.warning("compare %s: %s", name, exc)
                    summary[key]["unreadable"] += 1
                    continue
                for sid in ids:
                    missing.append((kind, name, prov, el, sid, "file_missing_v3"))
                summary[key]["files_missing_v3"] += 1
                summary[key]["only_v2"] += len(ids)
                summary[key]["missing:file_missing_v3"] += len(ids)
                continue
            try:
                stats, miss, vd = compare_file(d2 / name, d3 / name)
            except (OSError, ValueError) as exc:
                log.warning("compare %s: %s", name, exc)
                summary[key]["unreadable"] += 1
                continue
            rows.append((kind, name, prov, el, stats))
            for k in ("both", "only_v2", "only_v3", "val_diff", "meta_diff"):
                summary[key][k] += stats[k]
            summary[key]["files"] += 1
            summary[key]["max_abs_diff_x1000"] = max(summary[key]["max_abs_diff_x1000"],
                                                     round(stats["max_abs_diff"] * 1000))
            for sid in miss:
                why = reason_missing(prov, sid, known, el)
                missing.append((kind, name, prov, el, sid, why))
                summary[key][f"missing:{why}"] += 1
            for sid, a, b, d in vd[:max_values]:
                values.append((kind, name, prov, el, sid, a, b, "inf" if d == float("inf") else f"{d:.3f}"))
    for (prov, kind, el), n in only_v3_files.items():
        summary[(prov, kind, el)]["files_only_v3"] += n

    tag = day.strftime("%Y%m%d")
    out.mkdir(parents=True, exist_ok=True)
    _csv(out / f"compare_{tag}.csv",
         ["kind", "file", "provider", "element", "both", "only_v2", "only_v3", "val_diff",
          "max_abs_diff", "meta_diff"],
         [(k, n, p, e, s["both"], s["only_v2"], s["only_v3"], s["val_diff"],
           f"{s['max_abs_diff']:.3f}", s["meta_diff"]) for k, n, p, e, s in rows])
    _csv(out / f"missing_{tag}.csv", ["kind", "file", "provider", "element", "sourceId", "reason"], missing)
    _csv(out / f"values_{tag}.csv",
         ["kind", "file", "provider", "element", "sourceId", "v2", "v3", "abs_diff"], values)
    tmp = out / f"compare_{tag}.txt.part"
    tmp.write_text(summary_text(day, summary))
    tmp.replace(out / f"compare_{tag}.txt")
    unknown = sum(c["missing:unknown"] for c in summary.values())
    log.info("compare %s: %d files compared, %d CASE v2 station lines missing for an unknown "
             "reason, results in %s", day, len(rows), unknown, out)
    return summary


def summary_text(day: dt.date, summary: dict) -> str:
    head = (f"CASE v2 / CASE v3 comparison, {day}  (hour01 = hourly files, day = daily files)\n"
            "missing (CASE v2 stations not in CASE v3): sefi = SE/FI station in a Frost file "
            "(now from FMI/SMHI), known = not in Frost v1, nofile = CASE v3 file missing, "
            "unknown = to look at\n\n")
    cols = (f"{'provider':8} {'kind':6} {'element':16} {'files':>5} {'both':>7} {'only_v2':>7} "
            f"{'only_v3':>7} {'val_diff':>8} {'max|d|':>7} {'meta':>6}  missing: sefi/known/nofile/unknown  "
            f"v3-only files\n")
    lines = []
    for (prov, kind, el), c in sorted(summary.items()):
        lines.append(f"{prov:8} {kind:6} {el:16} {c['files']:5} {c['both']:7} {c['only_v2']:7} "
                     f"{c['only_v3']:7} {c['val_diff']:8} {c['max_abs_diff_x1000'] / 1000:7.3f} "
                     f"{c['meta_diff']:6}  {c['missing:sefi_in_frost']}/{c['missing:known_frost']}/"
                     f"{c['missing:file_missing_v3']}/{c['missing:unknown']}  {c['files_only_v3']}\n")
    return head + cols + "".join(lines)


def _csv(path: Path, header, rows) -> None:
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)
    tmp.replace(path)
