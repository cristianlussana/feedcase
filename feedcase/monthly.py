"""Monthly files from the CASE v3 daily files (new in CASE v3; CASE v2 has none).

For a month M, every daily file of the month in raw/day is grouped by provider, element
and window:
  {prefix}_{EL}_{YYYYMMDD}.txt          -> raw/month/%Y/{prefix}_{EL}_{YYYYMM}.txt
  {prefix}_{EL}_{HH}to{HH}_{YYYYMMDD}.txt -> raw/month/%Y/{prefix}_{EL}_{HH}to{HH}_{YYYYMM}.txt
Function from the element name: RR* -> sum, TAM* -> mean, TAX* -> max, TAN* -> min
(other elements are skipped). Completeness (decision B, 12 Dec 2026): sums need every
day of the month (`frac_sum`, default 1.0), mean/max/min at least `frac` (0.9) of the
days; no gap filling. Precipitation -1 counts as 0. Values rounded half up to
`decimals` (1). Coordinates from the first day the station appears. Files are merged
and written atomically, as every CASE v3 file.
"""

from __future__ import annotations

import calendar
import datetime as dt
import logging
import re
from collections import defaultdict
from dataclasses import dataclass

from . import storage
from .config import Config
from .names import monthly_path
from .providers.frost import round_case
from .stationfile import Row, format_number, read_station_file, update_station_file

log = logging.getLogger("feedcase.monthly")

FUN = (("RR", "sum"), ("TAM", "mean"), ("TAX", "max"), ("TAN", "min"))


def fun_of(element: str) -> str | None:
    for start, fun in FUN:
        if element.startswith(start):
            return fun
    return None


def month_days(month: dt.date) -> list[dt.date]:
    n = calendar.monthrange(month.year, month.month)[1]
    return [dt.date(month.year, month.month, d) for d in range(1, n + 1)]


def _num(text: str) -> float | None:
    try:
        v = float(text)
    except ValueError:
        return None
    return None if v != v else v


@dataclass
class MonthlyResult:
    provider: str
    element: str
    window: str | None
    stations: int
    written: bool


def daily_files(cfg: Config, month: dt.date, providers=None) -> dict:
    """{(provider, element, window): {day: path}} for the daily files of the month (providers: only these)."""
    provs = [p for p in cfg.providers if not providers or p in providers]
    prefixes = {cfg.providers[p]: p for p in provs}
    pat = re.compile(r"^(?P<prefix>[a-z]+_[A-Za-z]+)_(?P<el>[A-Za-z0-9]+(?:_(?:1|010))?)"
                     r"(?:_(?P<win>\d\dto\d\d))?_(?P<d>\d{8})\.txt$")
    out = defaultdict(dict)
    for day in month_days(month):
        folders = {cfg.folder("day", day, prov) for prov in provs}
        for p in sorted(p for f in folders for p in storage.list_files(f)):
            m = pat.match(p.name)
            if not m or m.group("prefix") not in prefixes or m.group("d") != f"{day:%Y%m%d}":
                continue
            if p.parent != cfg.folder("day", day, prefixes[m.group("prefix")]):
                continue            # a stream's files count only in its own folder
            out[(prefixes[m.group("prefix")], m.group("el"), m.group("win"))][day] = p
    return out


def monthly_rows(files: dict, days: list[dt.date], fun: str, frac: float, frac_sum: float,
                 decimals: int, precip: bool) -> list[Row]:
    meta, vals = {}, defaultdict(list)
    for day in days:
        p = files.get(day)
        if p is None:
            continue
        for r in read_station_file(p):
            v = _num(r.value)
            if v is None:
                continue
            if precip and v == -1:
                v = 0.0
            meta.setdefault(r.sourceId, (r.lon, r.lat, r.z))
            vals[r.sourceId].append(v)
    need = (frac_sum if fun == "sum" else frac) * len(days)
    rows = []
    for sid, x in vals.items():
        if len(x) < need - 1e-9:
            continue
        if fun == "sum":
            v = sum(x)
        elif fun == "mean":
            v = sum(x) / len(x)
        else:
            v = max(x) if fun == "max" else min(x)
        lon, lat, z = meta[sid]
        rows.append(Row(sid, lon, lat, z, format_number(round_case(v, decimals))))
    return rows


def aggregate_month(cfg: Config, month: dt.date, providers=None) -> list[MonthlyResult]:
    """All monthly files of one month (from the daily files on disk); providers: only of these."""
    month = month.replace(day=1)
    frac = float(cfg.get("monthly", "frac", 0.9))
    frac_sum = float(cfg.get("monthly", "frac_sum", 1.0))
    decimals = int(cfg.get("monthly", "decimals", 1))
    days = month_days(month)
    out = []
    for (prov, el, win), files in sorted(daily_files(cfg, month, providers).items(), key=lambda x: (x[0][0], x[0][1], x[0][2] or "")):
        fun = fun_of(el)
        if fun is None:
            continue
        rows = monthly_rows(files, days, fun, frac, frac_sum, decimals, el.startswith("RR"))
        written = False
        if rows:
            stats = update_station_file(monthly_path(cfg, prov, el, month, win), rows)
            written = bool(stats.written)
        out.append(MonthlyResult(prov, el, win, len(rows), written))
    log.info("monthly %s: %d products, %d with stations, %d files written", month.strftime("%Y-%m"),
             len(out), sum(1 for r in out if r.stations), sum(1 for r in out if r.written))
    return out
