"""Europe section of the monitor: the European streams ([eu] table: Lithuania, Latvia,
Estonia, later Germany, Italy, …), kept apart from the Nordic streams (decision 29 Dec 2026).

Tables eu_hour01_YYYYMM.csv, eu_day_YYYYMM.csv, eu_fresh_YYYYMM.csv (same format as the main
ones); figures eu_heat_hourly_<p>.png, eu_heat_daily_<p>.png, eu_jobs.png, eu_freshness_TA.png,
eu_map_streams.png, eu_map_TA.png. No CASE v2 comparison (CASE v2 has none of these streams).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from . import plots
from .store import add_ratio, read_stations, update_daily_counts, update_freshness, update_hourly_counts


def eu_providers(cfg) -> dict[str, str]:
    return {p: pre for p, pre in cfg.providers.items() if cfg.nation(p)}


def extent_of(df: pd.DataFrame) -> tuple[float, float, float, float]:
    if df.empty:
        return (-11.0, 32.0, 35.0, 71.5)
    lo0, lo1 = float(df["lon"].min()), float(df["lon"].max())
    la0, la1 = float(df["lat"].min()), float(df["lat"].max())
    return (lo0 - 2, lo1 + 2, la0 - 1.5, la1 + 1.5)


def figures(cfg, s, geo, now: dt.datetime, jobs: pd.DataFrame, provider_status) -> tuple[list[Path], list[dict]]:
    provs = eu_providers(cfg)
    if not provs:
        return [], []
    e = dataclasses.replace(s, providers=provs, stem="eu_", v2_raw=None)
    st, out = e.staging_dir, e.out_dir
    hourly = add_ratio(update_hourly_counts(cfg, e, now), ["provider", "element"], hour_of_day=True)
    daily = add_ratio(update_daily_counts(cfg, e, now), ["provider", "element", "window"], hour_of_day=False)
    fresh = update_freshness(cfg, e, hourly, now)
    ejobs = jobs[jobs["provider"].isin(list(provs))] if len(jobs) else jobs
    status = [provider_status(p, hourly, ejobs, fresh, [], now) for p in provs]
    written = []
    hstart = pd.Timestamp(now - dt.timedelta(days=e.hourly_window_days))
    dstart = pd.Timestamp(now.date() - dt.timedelta(days=e.daily_window_days))
    for p, pre in provs.items():
        h = hourly[(hourly["provider"] == p) & (hourly["time"] >= hstart)]
        els = [x for x in e.hourly_elements if h[h["element"] == x]["n_v3"].notna().any()]
        written.append(plots.heatmap(h, els or ["TA"], "time", "element",
                                     f"{pre}: hourly files, last {e.hourly_window_days} days",
                                     st, out, f"eu_heat_hourly_{p}.png", hourly=True))
        d = daily[(daily["provider"] == p) & (daily["date"] >= dstart)].copy()
        d["row"] = d["element"] + d["window"].map(lambda w: f" {w}" if w else "")
        rows = [r for r in dict.fromkeys(d.sort_values(["element", "window"])["row"])
                if d[d["row"] == r]["n_v3"].notna().any()]
        written.append(plots.heatmap(d, rows or ["RR 06to06"], "date", "row",
                                     f"{pre}: daily files, last {e.daily_window_days} days",
                                     st, out, f"eu_heat_daily_{p}.png", hourly=False))
    expected = int(cfg.get("monitor", "eu_expected_jobs", 50))
    written.append(plots.jobs_figure(ejobs, expected, st, out, "eu_jobs.png"))
    written.append(plots.freshness_figure(fresh, "TA", st, out, "eu_freshness_TA.png"))
    # maps: stations per stream and TA values, newest hour with files (3 h back)
    T = (now - dt.timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    frames = []
    for p, pre in provs.items():
        df = read_stations(cfg.folder("hour01", T, p) / f"{pre}_TA_{T:%Y%m%d%H}.txt")
        if df is not None:
            frames.append(df.assign(provider=p))
    ta = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["sourceId", "lon", "lat", "z", "value", "provider"])
    ext = extent_of(ta)
    written.append(plots.map_streams(ta, f"European streams: TA stations {T:%Y-%m-%d %H} UTC", geo, ext,
                                     st, out, "eu_map_streams.png"))
    written.append(plots.map_values(ta, f"European streams: TA {T:%Y-%m-%d %H} UTC", "°C", geo, st, out,
                                    "eu_map_TA.png", cmap="RdBu_r", center=0.0, extent=ext))
    return written, status
