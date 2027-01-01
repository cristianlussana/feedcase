"""Europe section of the monitor: the European streams ([eu] table: Lithuania, Latvia,
Estonia, later Germany, Italy, …), kept apart from the Nordic streams (decision 29 Dec 2026).

Tables eu_hour01_YYYYMM.csv, eu_day_YYYYMM.csv, eu_fresh_YYYYMM.csv (same format as the main
ones); figures eu_heat_hourly_<p>.png, eu_heat_daily_<p>.png, eu_jobs.png, eu_freshness_TA.png,
eu_map_streams.png, eu_map_TA.png, eu_map_RR.png (daily RR 06to06 of yesterday). No CASE v2 comparison (CASE v2 has none of these streams).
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
    extra = cfg.get("monitor", "eu_extra_lag_h", {}) or {}
    element = cfg.get("monitor", "eu_status_element", {}) or {}
    status = [provider_status(p, hourly, ejobs, fresh, [], now, element.get(p, "TA"), float(extra.get(p, 0)))
              for p in provs]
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
    # maps: stations per stream, TA values and density, at one fixed hour
    # a fixed hour every stream has: most countries are fetched once a night (1 Jan 2027), so "now - 3 h"
    # would be empty for them; 12 UTC of yesterday is in every stream by the time the page is drawn
    T = dt.datetime.combine(now.date() - dt.timedelta(days=1), dt.time(12))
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
    D = now.date() - dt.timedelta(days=1)
    rr = daily_rr(cfg, provs, D)
    for x in status:
        n = int((rr["provider"] == x["provider"]).sum())
        x["lines"] = list(x["lines"]) + [f"daily RR {D:%d %b} (06to06): {n} stations"]
    vmax = max(5.0, float(rr["value"].quantile(0.98))) if rr["value"].notna().any() else 5.0
    written.append(plots.map_values(rr, f"Daily RR {D} (06→06 UTC; DWD official)", "mm", geo, st, out,
                                    "eu_map_RR.png", cmap="Blues", vmin=0, vmax=vmax,
                                    extent=extent_of(pd.concat([ta, rr], ignore_index=True))))
    for el in ("TA", "RR_1"):
        written.append(density_map(cfg, geo, provs, el, T, st, out))
    return written, status


# daily RR on the CASE standard window 06->06 (end day): the stream's window file from hourly RR_1,
# or its official daily file where that already has this period (DWD: RS shifted +1 day, more stations)
OFFICIAL_RR = ("dwd",)


def daily_rr(cfg, provs: dict, D: dt.date) -> pd.DataFrame:
    frames = []
    for p, pre in provs.items():
        folder = cfg.folder("day", D, p)
        names = ([f"{pre}_RR_{D:%Y%m%d}.txt"] if p in OFFICIAL_RR else []) + [f"{pre}_RR_06to06_{D:%Y%m%d}.txt"]
        for name in names:
            df = read_stations(folder / name)
            if df is not None:
                frames.append(df.assign(provider=p))
                break
    return (pd.concat(frames, ignore_index=True) if frames else
            pd.DataFrame(columns=["sourceId", "lon", "lat", "z", "value", "provider"]))


NORDIC_STREAMS = ("frost", "fmi", "smhi", "dmi")


def density_table(cfg, geo, provs: dict, element: str, T: dt.datetime) -> tuple[pd.DataFrame, dict]:
    """Stations with a value per country for hour T. European streams: the country of the stream
    ([eu] table). Nordic streams (for comparison): point in country, stations at the same place
    (0.01 deg) counted once, because Frost, FMI, SMHI and DMI share some stations."""
    from .geo import NORDIC, area_km2
    nations = {p: cfg.nation(p) for p in provs}
    # European part only: Natural Earth's France has French Guiana, Reunion, ... (the mf stream is
    # mainland + Corsica), so area and density would be wrong without the clip
    from shapely.geometry import box as _box
    europe = _box(-25.0, 34.0, 45.0, 72.0)
    shapes = {n: g.intersection(europe) for n, g in geo.countries_by_name(sorted(set(nations.values()))).items()}
    # Nordic countries: mainland only (Svalbard and Jan Mayen are cut off, so Norway's area and density
    # are those of the whole mainland, comparable with the fylke map)
    from shapely.geometry import box
    main = box(-6.0, 53.0, 33.0, 71.5)
    nordic_shapes = ({name.lower(): g.intersection(main) for name, g in geo.countries().items()}
                     if hasattr(geo, "countries") else {})
    rows = []
    count = {}
    for p, pre in provs.items():
        df = read_stations(cfg.folder("hour01", T, p) / f"{pre}_{element}_{T:%Y%m%d%H}.txt")
        if df is not None:
            count[nations[p]] = count.get(nations[p], 0) + int(df["value"].notna().sum())
    for n, g in shapes.items():
        rows.append({"country": n, "group": "europe", "stations": count.get(n, 0), "area_km2": area_km2(g)})
    if nordic_shapes:
        frames = []
        for p in NORDIC_STREAMS:
            if p not in cfg.providers:
                continue
            df = read_stations(cfg.folder("hour01", T, p) / f"{cfg.prefix(p)}_{element}_{T:%Y%m%d%H}.txt")
            if df is not None:
                frames.append(df[df["value"].notna()])
        pts = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["lon", "lat"])
        pts = pts.assign(k=list(zip(pts["lon"].round(2), pts["lat"].round(2)))).drop_duplicates("k")
        import shapely
        xy = shapely.points(pts["lon"].to_numpy(float), pts["lat"].to_numpy(float)) if len(pts) else []
        for name, g in nordic_shapes.items():
            n = int(shapely.contains(g, xy).sum()) if len(pts) else 0
            rows.append({"country": name, "group": "nordic", "stations": n, "area_km2": area_km2(g)})
            shapes[name] = g
    t = pd.DataFrame(rows, columns=["country", "group", "stations", "area_km2"])
    t["density"] = 1000 * t["stations"] / t["area_km2"]
    return t.sort_values(["group", "country"]).reset_index(drop=True), shapes


def density_map(cfg, geo, provs, element, T, st, out) -> Path:
    t, shapes = density_table(cfg, geo, provs, element, T)
    out.mkdir(parents=True, exist_ok=True)
    t.round({"area_km2": 0, "density": 2}).to_csv(out / f"eu_density_{element}.csv", index=False)
    eu = [shapes[c] for c in t.loc[t["group"] == "europe", "country"] if c in shapes]
    if eu:
        import shapely
        x0, y0, x1, y1 = shapely.union_all(eu + [shapes[c] for c in t.loc[t["group"] == "nordic", "country"]]).bounds
        ext = (max(x0 - 1, -25.0), min(x1 + 1, 45.0), max(y0 - 1, 34.0), min(y1 + 1, 72.0))
    else:
        ext = None
    return plots.map_country_density(t, shapes, geo, f"{element} stations per 1000 km² ({T:%d %b %H} UTC)",
                                     ext, st, out, f"eu_map_density_{element}.png")
