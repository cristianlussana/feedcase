"""PWS (private weather stations): daily CASE files from the MET Nordic hourly station files.

Design: project doc `case_v3_pws_design.md` (decided with Cristian, 28 Dec 2026).

Input: hourly files `obs_ta_*` and `obs_rr1_*` (hour-ending UTC, `lat;lon;elev;value;prid;dqc`),
from a list of strftime templates per variable (`[pws] ta`, `[pws] rr`); for each hour the
first existing file is used. Nothing is downloaded.

Rules per hourly file: keep prid in `[pws] prids` (3 Netatmo, 5 SVV, 6 Bergen,
8 Luftambulanse, 9 Holfuy, 10 Cordulus), dqc == 0 and a value. Station = prid + position
rounded to 5 decimals (+ elevation, strict); Cordulus (`[pws] cluster_m`, 50 m): positions
within 50 m and with the same elevation are one station (greedy, in time order; id = first
position of the window, lon/lat written = mean position). A station seen twice in one file:
that station-hour is left out. A station whose elevation changes inside the window is left
out for that window.

Day windows (as the other providers' window files):
  RR_06to06 (sum), TAMRR_06to06 (mean), TAXRR_06to06 / TANRR_06to06 (max/min),
  TAX_18to18 / TAN_18to18 (max/min), TAM_00to00 (mean).
Only hours whose file exists count (file-hours); a window needs >= `min_files` (0.7) x 24
file-hours. Single missing hours are filled per station (Theil-Sen through the 2 observations
before and 1-2 after; at the window edges the observations just outside the window are
used, else extrapolation from the first/last 3 observations; precipitation: 0 when both
neighbours are 0, never negative). A station needs n (observed + filled) >=
ceil(minfrac x file-hours): `minfrac_ta` 0.95, `minfrac_rr` 0.98. Mean = sum/n,
RR = sum/n x 24, max/min of observed hours only (TAN/TAX from instant hourly values: less
extreme than sensor extremes). z = elev from the file, DEM where missing.
Station id `PWS<key>:<prid>`, key = (lat5 + 9e6) * 1e10 + (lon5 + 1.8e7) * 100 + prid.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import warnings
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .aggregate import r_round
from .names import daily_path, window_label
from .stationfile import Row, format_number, update_station_file

log = logging.getLogger("feedcase.pws")

YR = "/lustre/arkivB/projects/metproduction/yr_short/%Y/%m/%d"
ARCH = "/lustre/storeB/project/metkl/klinogrid/archive/met_nordic_analysis"
DEFAULT_TA = [f"{YR}/obs_ta_%Y%m%dT%HZ.txt", f"{ARCH}/v3_work/%Y/%m/%d/obs_ta_%Y%m%dT%HZ.txt"]
DEFAULT_RR = [f"{YR}/obs_rr1_%Y%m%dT%HZ.txt", f"{ARCH}/v4_work/%Y/%m/%d/obs_rr1_%Y%m%dT%HZ.txt"]
PRIDS = [3, 5, 6, 8, 9, 10]

# (variable, window end hour, output element, function)
PRODUCTS = [("rr", 6, "RR", "sum"),
            ("ta", 6, "TAMRR", "mean"), ("ta", 6, "TAXRR", "max"), ("ta", 6, "TANRR", "min"),
            ("ta", 18, "TAX", "max"), ("ta", 18, "TAN", "min"),
            ("ta", 0, "TAM", "mean")]
PAD = 2          # hours read on each side of a window (edge filling)


def station_key(lat5: int, lon5: int, prid: int) -> int:
    return (lat5 + 9_000_000) * 10**10 + (lon5 + 18_000_000) * 100 + prid


def theil_sen(x, y, x0: float) -> float:
    """Value at x0 of the Theil-Sen line through (x, y): median of pairwise slopes,
    intercept = median(y - slope x)."""
    x = np.asarray(x, float); y = np.asarray(y, float)
    slopes = [(y[j] - y[i]) / (x[j] - x[i]) for i in range(len(x)) for j in range(i + 1, len(x))
              if x[j] != x[i]]
    b = float(np.median(slopes)) if slopes else 0.0
    a = float(np.median(y - b * x))
    return a + b * x0


def fill_single_gaps(hours: np.ndarray, M: np.ndarray, lo: int, hi: int, precip: bool):
    """Fill single missing hours of the columns lo..hi-1 (the window) of M (stations x file-hours,
    NaN = missing; columns outside lo..hi are the padding). Returns (filled matrix, filled mask)."""
    F = M.copy()
    obs = ~np.isnan(M)
    filled = np.zeros_like(obs)
    ncol = M.shape[1]
    for j in range(lo, hi):
        miss = ~obs[:, j]
        if not miss.any():
            continue
        left = obs[:, j - 1] if j - 1 >= 0 else np.zeros(len(M), bool)
        right = obs[:, j + 1] if j + 1 < ncol else np.zeros(len(M), bool)
        # interior (neighbours on both sides, inside the window or in the padding)
        for s in np.where(miss & left & right)[0]:
            cols = ([j - 2] if j - 2 >= 0 and obs[s, j - 2] else []) + [j - 1, j + 1] \
                + ([j + 2] if j + 2 < ncol and obs[s, j + 2] else [])
            if precip and M[s, j - 1] == 0 and M[s, j + 1] == 0:
                v = 0.0
            else:
                v = theil_sen(hours[cols], M[s, cols], hours[j])
            F[s, j] = max(v, 0.0) if precip else v
            filled[s, j] = True
        # window edges without a neighbour outside: extrapolate from 3 observations inside
        if j == lo:
            cand = miss & ~left & (j + 3 < hi)
            for s in np.where(cand)[0]:
                cols = [j + 1, j + 2, j + 3]
                if obs[s, cols].all():
                    v = theil_sen(hours[cols], M[s, cols], hours[j])
                    F[s, j] = max(v, 0.0) if precip else v
                    filled[s, j] = True
        if j == hi - 1:
            cand = miss & ~right & (j - 3 >= lo)
            for s in np.where(cand)[0]:
                cols = [j - 3, j - 2, j - 1]
                if obs[s, cols].all() and not filled[s, j]:
                    v = theil_sen(hours[cols], M[s, cols], hours[j])
                    F[s, j] = max(v, 0.0) if precip else v
                    filled[s, j] = True
    return F, filled


@dataclass
class Station:
    sid: str
    lon: float
    lat: float
    z: float | None


class Pws:
    """`pws` stream: daily files from the hourly MET Nordic station files (local only)."""

    def __init__(self, cfg, dem=None):
        self.cfg = cfg
        g = lambda k, d: cfg.get("pws", k, d)  # noqa: E731
        self.templates = {"ta": list(g("ta", DEFAULT_TA)), "rr": list(g("rr", DEFAULT_RR))}
        self.prids = set(int(p) for p in g("prids", PRIDS))
        self.cluster_m = {int(k): float(v) for k, v in dict(g("cluster_m", {"10": 50.0})).items()}
        self.min_files = float(g("min_files", 0.7))
        self.minfrac = {"ta": float(g("minfrac_ta", 0.95)), "rr": float(g("minfrac_rr", 0.98))}
        self.dem = dem
        self._cache: dict = {}

    # ------------------------------------------------------------- reading
    def hour_file(self, var: str, t: dt.datetime) -> Path | None:
        for tmpl in self.templates[var]:
            p = Path(t.strftime(tmpl))
            if p.is_file():
                return p
        return None

    def read_hour(self, var: str, t: dt.datetime) -> pd.DataFrame | None:
        k = (var, t)
        if k in self._cache:
            return self._cache[k]
        p = self.hour_file(var, t)
        df = None
        if p is not None:
            raw = pd.read_csv(p, sep=";", usecols=["lat", "lon", "elev", "value", "prid", "dqc"],
                              na_values=["NA", "NaN", ""])
            raw = raw[raw["prid"].isin(self.prids) & (raw["dqc"] == 0) & raw["value"].notna()]
            df = pd.DataFrame({
                "lat5": np.round(raw["lat"].to_numpy(float) * 1e5).astype(np.int64),
                "lon5": np.round(raw["lon"].to_numpy(float) * 1e5).astype(np.int64),
                "elev": raw["elev"].to_numpy(float), "value": raw["value"].to_numpy(float),
                "prid": raw["prid"].to_numpy(int)})
        self._cache[k] = df
        return df

    # ------------------------------------------------------------- stations
    def _cluster(self, df: pd.DataFrame) -> pd.DataFrame:
        """Station of every row. Exact 5-decimal position, except prids in cluster_m: positions
        within cluster_m metres and with the same elevation are one station (greedy over the
        positions in order of first appearance; spatial hash; running-mean centre)."""
        df = df.copy()
        df["sta"] = station_key(df["lat5"].to_numpy(np.int64), df["lon5"].to_numpy(np.int64),
                                df["prid"].to_numpy(np.int64))
        for prid, tol in self.cluster_m.items():
            sel = df["prid"] == prid
            if not sel.any():
                continue
            pos = df.loc[sel, ["lat5", "lon5", "elev"]].drop_duplicates()
            grid: dict = {}
            mapping = {}
            for la5, lo5, el in pos.itertuples(index=False):
                la, lo = la5 / 1e5, lo5 / 1e5
                kx = 111195.0 * math.cos(math.radians(la))
                cy, cx = int(la * 111195.0 // tol), int(lo * kx // tol)
                hit = None
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        for c in grid.get((cy + dy, cx + dx), ()):
                            same_z = (el == c[2]) or (np.isnan(el) and np.isnan(c[2]))
                            if same_z and ((la - c[0]) * 111195.0) ** 2 + ((lo - c[1]) * kx) ** 2 <= tol * tol:
                                hit = c
                                break
                        if hit:
                            break
                    if hit:
                        break
                if hit is None:
                    hit = [la, lo, el, int(station_key(la5, lo5, prid)), 0]
                    grid.setdefault((cy, cx), []).append(hit)
                hit[4] += 1
                hit[0] += (la - hit[0]) / hit[4]
                hit[1] += (lo - hit[1]) / hit[4]
                mapping[(la5, lo5, el if not np.isnan(el) else None)] = hit[3]
            df.loc[sel, "sta"] = [mapping[(a, b, c if not np.isnan(c) else None)]
                                  for a, b, c in zip(df.loc[sel, "lat5"], df.loc[sel, "lon5"], df.loc[sel, "elev"])]
        return df

    def matrix(self, var: str, hours: list[dt.datetime]):
        """Stations x existing file-hours. Returns (file hours, matrix, station info, station ids)."""
        frames = []
        have = []
        for t in hours:
            df = self.read_hour(var, t)
            if df is None:
                continue
            have.append(t)
            frames.append(df.assign(col=len(have) - 1, t=t))
        if not frames:
            return [], np.zeros((0, 0)), pd.DataFrame(), []
        df = pd.concat(frames, ignore_index=True)
        df = df.sort_values(["col"], kind="stable")
        df = self._cluster(df)
        # a station twice in one file: that station-hour out
        dup = df.duplicated(["sta", "col"], keep=False)
        # elevation must not change inside the window (strict)
        nelev = df.groupby("sta")["elev"].nunique(dropna=False)
        bad = set(nelev.index[nelev > 1])
        info = (df[~df["sta"].isin(bad)].groupby("sta")
                .agg(lat=("lat5", "mean"), lon=("lon5", "mean"), elev=("elev", "first"), prid=("prid", "first")))
        df = df[~dup & ~df["sta"].isin(bad)]
        ids = list(info.index)
        pos = {k: i for i, k in enumerate(ids)}
        M = np.full((len(ids), len(have)), np.nan)
        M[[pos[k] for k in df["sta"]], df["col"].to_numpy()] = df["value"].to_numpy()
        return have, M, info, ids

    # ------------------------------------------------------------- days
    def day_rows(self, var: str, end_hour: int, day: dt.date) -> dict[str, list[Row]] | None:
        """Rows of every product of (var, end_hour) for `day`; None if too few files."""
        end = dt.datetime.combine(day, dt.time()) + dt.timedelta(hours=end_hour if end_hour else 24)
        window = [end - dt.timedelta(hours=k) for k in range(23, -1, -1)]
        padded = ([window[0] - dt.timedelta(hours=k) for k in range(PAD, 0, -1)] + window
                  + [end + dt.timedelta(hours=k) for k in range(1, PAD + 1)])
        have, M, info, ids = self.matrix(var, padded)
        inwin = [i for i, t in enumerate(have) if window[0] <= t <= end]
        if len(inwin) < math.ceil(self.min_files * 24):
            log.info("pws %s %s %s: %d of 24 files, no file", var, window_label(end_hour), day, len(inwin))
            return None
        lo, hi = inwin[0], inwin[-1] + 1
        hours = np.array([(t - window[0]).total_seconds() / 3600 for t in have])
        precip = var == "rr"
        F, filled = fill_single_gaps(hours, M, lo, hi, precip)
        W, Wobs = F[:, lo:hi], ~np.isnan(M[:, lo:hi])
        n = (~np.isnan(W)).sum(axis=1)
        need = math.ceil(self.minfrac[var] * (hi - lo))
        ok = n >= need
        out: dict[str, list[Row]] = {}
        for v, eh, el, fun in PRODUCTS:
            if v != var or eh != end_hour:
                continue
            rows = []
            with np.errstate(all="ignore"), warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                if fun == "mean":
                    val = np.nansum(W, axis=1) / n
                elif fun == "sum":
                    val = np.nansum(W, axis=1) / n * 24
                else:
                    O = np.where(Wobs, M[:, lo:hi], np.nan)
                    val = np.nanmax(O, axis=1) if fun == "max" else np.nanmin(O, axis=1)
            for i in np.where(ok & np.isfinite(val))[0]:
                st = self.station(ids[i], info.iloc[i])
                rows.append(Row(st.sid, format_number(round(st.lon, 5)), format_number(round(st.lat, 5)),
                                format_number(st.z), format_number(r_round(float(val[i]), 3))))
            out[el] = rows
        return out

    def station(self, key: int, rec) -> Station:
        lat, lon = rec["lat"] / 1e5, rec["lon"] / 1e5
        z = None if pd.isna(rec["elev"]) else float(rec["elev"])
        if z is None and self.dem is not None:
            z = self.dem.elevation(lat, lon)
        return Station(f"PWS{key}:{int(rec['prid'])}", lon, lat, z)

    def daily(self, first: dt.date, last: dt.date) -> dict:
        """Write the PWS window files of the days first..last. Returns {path: (stations, stats)}."""
        summary = {}
        day = first
        while day <= last:
            for var, end_hour in (("rr", 6), ("ta", 6), ("ta", 18), ("ta", 0)):
                res = self.day_rows(var, end_hour, day)
                for el, rows in (res or {}).items():
                    if not rows:
                        continue
                    path = daily_path(self.cfg, "pws", el, day, window_label(end_hour))
                    stats = update_station_file(path, rows)
                    summary[str(path)] = (len(rows), stats)
            self._cache = {k: v for k, v in self._cache.items() if k[1].date() >= day}
            day += dt.timedelta(days=1)
        return summary
