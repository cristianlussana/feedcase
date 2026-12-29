"""PWS section of the monitor (kept apart from the other streams, decision 29 Dec 2026).

Tables in the monitor cache folder:
  pws_day_YYYYMM.csv   date;element;prid;n   stations per daily window file and prid
                       (prid "all" = whole file); days younger than `pws_recount_days`
                       (8) are counted again at every run, older ones once.
  pws_month.csv        month;element;prid;n  from the monthly files (last 2 months recounted).
Figures: pws_daily.png, pws_history.png, pws_map_prid.png, pws_map_TAM.png, pws_map_RR.png,
pws_elevation.png, pws_fylker.png, pws_map_fylke.png. Status lines for the PWS table.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
from pathlib import Path

import numpy as np
import pandas as pd

from . import plots
from .geo import band_labels, to_band

log = logging.getLogger("feedcase.monitor")

PRID_NAME = {"3": "Netatmo", "5": "SVV", "6": "Bergen", "8": "Luftambulanse", "9": "Holfuy",
             "10": "Cordulus"}
ELEMENTS = ["TAM_00to00", "TAMRR_06to06", "TAXRR_06to06", "TANRR_06to06", "TAX_18to18",
            "TAN_18to18", "RR_06to06"]


def _ids(path: Path) -> pd.Series | None:
    if not path.is_file():
        return None
    if path.stat().st_size == 0:
        return pd.Series([], dtype=str)
    return pd.read_csv(path, sep=";", usecols=["sourceId"], dtype=str)["sourceId"]


def _count_rows(ids: pd.Series) -> list[tuple[str, int]]:
    prid = ids.str.rsplit(":", n=1).str[-1]
    out = [("all", int(len(ids)))]
    out += [(str(p), int(n)) for p, n in prid.value_counts().items()]
    return out


def _atomic_csv(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    df.to_csv(tmp, sep=";", index=False)
    os.replace(tmp, path)


def update_daily(cfg, prefix: str, cache: Path, today: dt.date, days: int, recount: int) -> pd.DataFrame:
    start = today - dt.timedelta(days=days)
    months = sorted({(start + dt.timedelta(days=k)).strftime("%Y%m") for k in range(days + 1)})
    old = []
    for m in months:
        p = cache / f"pws_day_{m}.csv"
        if p.is_file():
            old.append(pd.read_csv(p, sep=";", dtype={"prid": str, "element": str}, parse_dates=["date"]))
    old = pd.concat(old, ignore_index=True) if old else pd.DataFrame(columns=["date", "element", "prid", "n"])
    limit = pd.Timestamp(today - dt.timedelta(days=recount))
    keep = old[old["date"] < limit]
    done = set(zip(keep["date"], keep["element"]))
    rows = []
    d = start
    while d <= today:
        folder = cfg.folder("day", d)
        for el in ELEMENTS:
            if (pd.Timestamp(d), el) in done:
                continue
            ids = _ids(folder / f"{prefix}_{el}_{d:%Y%m%d}.txt")
            if ids is None:
                continue
            rows += [(pd.Timestamp(d), el, p, n) for p, n in _count_rows(ids)]
        d += dt.timedelta(days=1)
    df = pd.concat([keep, pd.DataFrame(rows, columns=["date", "element", "prid", "n"])], ignore_index=True)
    df = df.drop_duplicates(["date", "element", "prid"], keep="last")
    df["date"] = pd.to_datetime(df["date"])
    df["n"] = pd.to_numeric(df["n"]).astype(int)
    for m, part in df.groupby(df["date"].dt.strftime("%Y%m")):
        _atomic_csv(part.sort_values(["date", "element", "prid"]), cache / f"pws_day_{m}.csv")
    return df[df["date"] >= pd.Timestamp(start)].reset_index(drop=True)


def update_monthly(cfg, prefix: str, cache: Path, today: dt.date) -> pd.DataFrame:
    p = cache / "pws_month.csv"
    old = (pd.read_csv(p, sep=";", dtype={"prid": str, "month": str}) if p.is_file()
           else pd.DataFrame(columns=["month", "element", "prid", "n"]))
    recent = {today.strftime("%Y%m"), (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y%m")}
    done = set(old.loc[~old["month"].isin(recent), "month"])
    root = Path(cfg.paths["root"]) / "raw" / "month"
    rows = []
    for ydir in sorted(root.glob("[12][0-9][0-9][0-9]")) if root.is_dir() else []:
        for f in ydir.glob(f"{prefix}_*.txt"):
            stem = f.name[len(prefix) + 1:-4]          # e.g. TAM_00to00_202506
            el, month = stem.rsplit("_", 1)
            if month in done or el not in ("TAM_00to00", "RR_06to06"):
                continue
            ids = _ids(f)
            rows += [(month, el, pr, n) for pr, n in _count_rows(ids)]
    new = pd.DataFrame(rows, columns=["month", "element", "prid", "n"])
    df = pd.concat([old[old["month"].isin(done)], new], ignore_index=True)
    df = df.drop_duplicates(["month", "element", "prid"], keep="last").sort_values(["month", "element", "prid"])
    _atomic_csv(df, p)
    return df


def status_lines(daily: pd.DataFrame, jobs: pd.DataFrame, now: dt.datetime) -> tuple[str, list[str], list[str]]:
    """PWS traffic light: critical if no ok pws step for 15 h or no TAM_00to00 file for 2 days;
    warning if yesterday's TAM count < 80 % of the 30-day median or a failed step in 24 h."""
    crit, warn, facts = [], [], []
    stamp = pd.Timestamp(now)
    if not jobs.empty:
        j = jobs[jobs["provider"] == "pws"]
        okj = j[j["ok"]]
        if okj.empty:
            crit.append("no ok pws step in the job window")
        else:
            age = (stamp - okj["end"].max()).total_seconds() / 3600
            facts.append(f"last ok pws step: {age:.1f} h ago")
            if age > 15:
                crit.append(f"no ok pws step for {age:.0f} h")
        nf = int((~j[j["start"] >= stamp - pd.Timedelta(hours=24)]["ok"]).sum())
        if nf:
            warn.append(f"{nf} failed pws steps in 24 h")
    t = daily[(daily["element"] == "TAM_00to00") & (daily["prid"] == "all")].sort_values("date")
    if t.empty:
        crit.append("no TAM_00to00 file")
    else:
        last = t.iloc[-1]
        lag = (stamp.normalize() - last["date"]).days
        med = t[t["date"] >= last["date"] - pd.Timedelta(days=30)]["n"].median()
        facts.append(f"newest TAM_00to00: {last['date']:%Y-%m-%d}, {int(last['n'])} stations (median {med:.0f})")
        if lag > 2:
            crit.append(f"newest TAM_00to00 file {lag} days old")
        if med and last["n"] < 0.8 * med:
            warn.append("TAM stations < 80 % of the 30-day median")
    level = "critical" if crit else "warning" if warn else "ok"
    return level, crit + warn, facts


def figures(cfg, s, geo, hyps, bands, now: dt.datetime, jobs: pd.DataFrame) -> tuple[list[Path], dict]:
    prefix = cfg.providers.get("pws")
    if not prefix:
        return [], {}
    st, out = s.staging_dir, s.out_dir
    today = now.date()
    daily = update_daily(cfg, prefix, s.cache_dir, today, s.daily_window_days + s.baseline_days,
                         int(cfg.get("monitor", "pws_recount_days", 8)))
    monthly = update_monthly(cfg, prefix, s.cache_dir, today)
    level, reasons, facts = status_lines(daily, jobs, now)
    written = []
    shown = daily[daily["date"] >= pd.Timestamp(today - dt.timedelta(days=s.daily_window_days))]
    written.append(plots.pws_daily_figure(shown, PRID_NAME, st, out, "pws_daily.png"))
    written.append(plots.pws_history_figure(monthly, PRID_NAME, st, out, "pws_history.png"))

    # newest complete day with a TAM_00to00 file (usually yesterday)
    from .store import read_stations
    day = None
    for k in range(1, 6):
        d = today - dt.timedelta(days=k)
        if (cfg.folder("day", d) / f"{prefix}_TAM_00to00_{d:%Y%m%d}.txt").is_file():
            day = d
            break
    if day is not None:
        def load(el):
            df = read_stations(cfg.folder("day", day) / f"{prefix}_{el}_{day:%Y%m%d}.txt")
            if df is None:
                df = pd.DataFrame(columns=["sourceId", "lon", "lat", "z", "value"])
            df = df.assign(prid=df["sourceId"].str.rsplit(":", n=1).str[-1])
            df["band"] = to_band(df["z"], bands)
            df["fylke"] = geo.fylke_of(df["lon"].to_numpy(float), df["lat"].to_numpy(float))
            return df
        tam, rr = load("TAM_00to00"), load("RR_06to06")
        written.append(plots.pws_map_prid(tam, PRID_NAME, geo, f"PWS stations with TAM {day} by provider",
                                          st, out, "pws_map_prid.png"))
        written.append(plots.map_values(tam, f"PWS TAM {day} (00to00)", "°C", geo, st, out,
                                        "pws_map_TAM.png", cmap="RdBu_r", center=0.0, size=3))
        vmax = max(5.0, float(rr["value"].quantile(0.98))) if rr["value"].notna().any() else 5.0
        written.append(plots.map_values(rr, f"PWS RR {day} (06to06)", "mm", geo, st, out,
                                        "pws_map_RR.png", cmap="Blues", vmin=0, vmax=vmax, size=3))
        land = hyps[hyps["region"] == "Nordic"].set_index("band")["share"] if len(hyps) else None
        written.append(plots.elevation_figure([(f"TAM {day}", tam, None), (f"RR {day}", rr, None)], land,
                                              band_labels(bands), "PWS: stations per elevation band (all)",
                                              st, out, "pws_elevation.png"))
        if geo.fylker:
            no = [(f"TAM {day}", tam[tam["fylke"].notna()], None), (f"RR {day}", rr[rr["fylke"].notna()], None)]
            written.append(plots.fylke_figure(no, [f.name for f in geo.fylker], "PWS in Norway: stations per fylke",
                                              st, out, "pws_fylker.png"))
            written.append(plots.map_fylke_density(
                no[0][1].groupby("fylke").size().rename("n").reset_index(), geo,
                f"PWS TAM stations per 1000 km² ({day})", st, out, "pws_map_fylke.png"))
    return written, {"level": level, "reasons": reasons, "lines": facts, "provider": "pws"}
