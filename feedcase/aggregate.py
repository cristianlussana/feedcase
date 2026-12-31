"""Daily values from hourly CASE files: a port of CASE v2's case_realtime_postproc.R.

For a product (provider, input element, function, window end hour, output
element) and a day D:

- window: the 24 hourly files ending at D <end_hour>:00 (for end_hour 0: D+1 00),
  i.e. 06to06 = D-1 07 ... D 06, 18to18 = D-1 19 ... D 18, 00to00 = D 01 ... D+1 00;
  the output file is labelled D;
- stations: every sourceId found in at least one of the 24 files, in order of first
  appearance; lon/lat/z from the first file where the station appears;
- RR and RR010 (output element): -1 -> 0;
- gap filling: a missing hour whose previous and next hours are both valid gets
  the mean of the two (first and last hour never; filled values are not used to
  fill other gaps);
- completeness (frac, CASE v2: 0.9 -> at least 22 of 24 valid values), see below;
- rounded to 3 decimals; stations without a value are not written; no file if no
  station has a value.

Completeness rule. The intended CASE v2 rule is per station: fewer than frac x 24
valid values -> no value, else the function of the valid values. But
case_realtime_postproc.R contains

    if ( length( ix <- which( count < (argv$frac*...)) > 0)) res[ix] <- res0[ix]

where `ix` becomes `which(...) > 0` (all TRUE) and is recycled over all stations:
as soon as ONE station of the file has too few values, EVERY station with a
remaining gap (after gap filling) gets no value (res0 = function without na.rm);
only if no station fails, stations with 22 or 23 values get the function of their
valid values. `frac_rule = "per_station"` (default since patch 0003) applies the
intended rule; `frac_rule = "casev2"` reproduces the R script exactly.

The arithmetic follows R: mean and sum in long double (80-bit, x86-64) in R's order
(mean with R's second pass), gap filling as stats::filter(c(.5, 0, .5), sides = 2),
rounding as R's round(x, 3) (R >= 4.0).
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import storage
from .config import Config, DailyProduct
from .names import daily_path, hourly_path, window_label
from .stationfile import MergeStats, Row, format_number, read_station_file, update_station_file

FUNCTIONS = ("mean", "max", "min", "sum")


def window_hours(day: dt.date, end_hour: int, n: int = 24) -> list[dt.datetime]:
    """The n hourly times of the window labelled `day`, oldest first."""
    end = dt.datetime.combine(day, dt.time()) + dt.timedelta(hours=end_hour if end_hour else 24)
    return [end - dt.timedelta(hours=n - 1 - k) for k in range(n)]


def _num(text: str) -> float | None:
    """Text field -> float (NA, empty or non-numeric -> None)."""
    try:
        x = float(text)
    except ValueError:
        return None
    return None if math.isnan(x) else x


def fill_the_gaps(x: list[float | None]) -> list[float | None]:
    """R fill_the_gaps(): a single missing value between two valid ones gets their mean."""
    n = len(x)
    if n < 3 or all(v is not None for v in x[1:n - 1]):
        return list(x)
    out = list(x)
    for i in range(1, n - 1):
        if x[i] is None and x[i - 1] is not None and x[i + 1] is not None:
            # stats::filter(c(.5, 0, .5), sides=2): 0.5*x[i+1] + 0*x[i] + 0.5*x[i-1]
            out[i] = (0.5 * x[i + 1] + 0.0) + 0.5 * x[i - 1]
    return out


def r_sum(values: list[float]) -> float:
    """R sum(): accumulated in long double, in order."""
    acc = np.longdouble(0.0)
    for v in values:
        acc += np.longdouble(v)
    return float(acc)


def r_mean(values: list[float]) -> float:
    """R mean() (summary.c): long double sum / n, then a correction pass."""
    n = len(values)
    s = np.longdouble(0.0)
    for v in values:
        s += np.longdouble(v)
    s /= n
    if math.isfinite(float(s)):
        t = np.longdouble(0.0)
        for v in values:
            t += np.longdouble(v) - s
        s += t / n
    return float(s)


def r_apply(values: list[float], fun: str) -> float:
    if fun == "mean":
        return r_mean(values)
    if fun == "sum":
        return r_sum(values)
    if fun == "max":
        return max(values)
    if fun == "min":
        return min(values)
    raise ValueError(f"unknown function {fun!r}")


def aggregate_values(x: list[float | None], fun: str, frac: float,
                     na_rm: bool = True) -> float | None:
    """Per-station rule: fun of the valid values if at least frac*len(x) are valid.
    With na_rm=False (R's res0): None as soon as one value is missing."""
    valid = [v for v in x if v is not None]
    if not valid or len(valid) < frac * len(x):
        return None
    if not na_rm and len(valid) < len(x):
        return None
    return r_apply(valid, fun)


def r_round(x: float, digits: int = 3) -> float:
    """round(x, digits) as in R >= 4.0 (fround.c): the closer of the two candidates,
    ties to the even last digit."""
    if x == 0 or not math.isfinite(x):
        return x
    sgn = -1.0 if x < 0 else 1.0
    x = abs(x)
    if (math.frexp(x)[1] - 1 + 0.5) * math.log10(2) + digits > 15:   # beyond DBL_DIG
        return sgn * x
    x10 = 10.0 ** digits
    xd = x * x10
    i10 = math.floor(xd)
    xd0 = i10 / x10
    xu = math.ceil(xd) / x10
    du, dd = xu - x, x - xd0
    return sgn * (xu if (du < dd or (du == dd and math.fmod(i10, 2.0) == 1)) else xd0)


def r_round3(x: float) -> float:
    return r_round(x, 3)


@dataclass
class DailyResult:
    path: Path
    stations: int
    stats: MergeStats | None


def daily_rows(cfg: Config, product: DailyProduct, day: dt.date) -> list[Row]:
    frac_rule = cfg.frac_rule
    """Compute the rows of one daily product for one day (nothing is written)."""
    hours = window_hours(day, product.end_hour)
    meta: dict[str, tuple[str, str, str]] = {}
    series: dict[str, list[float | None]] = {}
    for t, when in enumerate(hours):
        f = hourly_path(cfg, product.provider, product.input, when)
        if not storage.exists(f):
            continue
        for r in read_station_file(f):
            if r.sourceId not in meta:
                meta[r.sourceId] = (r.lon, r.lat, r.z)
                series[r.sourceId] = [None] * len(hours)
            series[r.sourceId][t] = _num(r.value)
    neg1 = product.out in ("RR", "RR010")
    filled = {}
    for sid, x in series.items():
        if neg1:
            x = [0.0 if v == -1 else v for v in x]
        filled[sid] = fill_the_gaps(x)
    n = len(hours)
    if frac_rule == "casev2":
        # R: one failing station switches every station to res0 (no na.rm)
        any_fail = any(sum(v is not None for v in x) < product.frac * n for x in filled.values())
        na_rm = not any_fail
    elif frac_rule == "per_station":
        na_rm = True
    else:
        raise ValueError(f"unknown frac_rule {frac_rule!r}")
    rows = []
    for sid, x in filled.items():
        value = aggregate_values(x, product.fun, product.frac, na_rm=na_rm)
        if value is None:
            continue
        lon, lat, z = meta[sid]
        rows.append(Row(sid, format_number(_num(lon)), format_number(_num(lat)),
                        format_number(_num(z)), format_number(r_round(value, 3))))
    return rows


def aggregate_day(cfg: Config, product: DailyProduct, day: dt.date) -> DailyResult:
    """Compute one daily product for one day and merge it into its file."""
    rows = daily_rows(cfg, product, day)
    path = daily_path(cfg, product.provider, product.out, day, window_label(product.end_hour))
    stats = update_station_file(path, rows) if rows else None
    return DailyResult(path, len(rows), stats)
