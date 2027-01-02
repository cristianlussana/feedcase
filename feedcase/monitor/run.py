"""feedcase monitor: update the monitor tables, draw the figures, write index.html.

Run as ``feedcase monitor --config <toml>`` (or ``python -m feedcase.monitor.run <toml>``).
Only reads CASE v3 / CASE v2 files; writes into ``[monitor] cache_dir`` and ``out_dir``.
"""

from __future__ import annotations

import datetime as dt
import html
import logging
import os
from pathlib import Path

import pandas as pd

from ..config import Config, load_config
from . import plots
from .geo import BANDS, band_labels, hypsometry, load_geo, to_band
from .store import (MonitorSettings, add_ratio, alert_time, availability, read_alerts, read_compare,
                    read_jobs, read_stations, unfinished_jobs, update_daily_counts, update_freshness,
                    update_hourly_counts)

log = logging.getLogger("feedcase.monitor")

# CASE v3 vs CASE v2 small multiples and comparison history
V2_HOURLY = [("frost", "TA", ""), ("frost", "RR_1", ""), ("frost", "UU", ""), ("frost", "PR", ""),
             ("fmi", "TA", ""), ("smhi", "TA", "")]
V2_DAILY = [("frost", "RR", ""), ("frost", "TAN", ""), ("frost", "TAX", ""),
            ("frost", "TAMRR", "06to06"), ("fmi", "RR", ""), ("dmi", "TAN", "")]
CMP_SERIES = [("frost", "hour01", "TA"), ("frost", "hour01", "UU"), ("frost", "hour01", "PR"),
              ("frost", "hour01", "RR_1"), ("frost", "day", "RR"), ("frost", "day", "TAN"),
              ("frost", "day", "TAX")]


# ALERT lines younger than this make a provider critical, older ones (up to 24 h) only a warning
ALERT_RECENT_H = 3
# hours since the last completed run of a Nordic cycle before the monitor warns: the longest pause in the
# crontab (daily: 20:25 to 06:25) plus the run itself; [monitor] cycle_max_age_h
CYCLE_MAX_AGE_H = {"hourly": 2, "catchup": 8, "daily": 12, "dailylate": 26, "monthly": 26}


def cycle_status(jobs: pd.DataFrame, killed: list[tuple], now: dt.datetime, max_age: dict | None = None) -> dict:
    """Traffic light of the Nordic cycles. Warning: no completed run for longer than `max_age` hours (a run
    skipped because of the lock does not count), or a job of the last 24 h that never ended (`killed`)."""
    limits = {**CYCLE_MAX_AGE_H, **(max_age or {})}
    stamp, warn, lines = pd.Timestamp(now), [], []
    for c, limit in limits.items():
        j = jobs[(jobs["cycle"] == c) & (jobs["provider"] != "")] if not jobs.empty else jobs
        if j.empty:
            warn.append(f"{c}: no completed run")
            continue
        end = j["end"].max()
        age = (stamp - end).total_seconds() / 3600
        lines.append(f"last {c}: {end:%d %H:%M}Z")
        if age > limit:
            warn.append(f"{c}: no completed run for {age:.0f} h")
    if killed:
        n = {}
        for _, c in killed:
            n[c] = n.get(c, 0) + 1
        warn.insert(0, "killed in 24 h: " + ", ".join(f"{k} {c}" for c, k in n.items()))
        lines.append("killed: " + ", ".join(f"{c} {t:%d %H:%M}Z" for t, c in killed[-6:]))
    return {"provider": "cycles", "level": "warning" if warn else "ok", "reasons": warn, "lines": lines}


def provider_status(prov: str, hourly: pd.DataFrame, jobs: pd.DataFrame, fresh: pd.DataFrame,
                    alerts: list[str], now: dt.datetime, element: str = "TA", extra_lag: float = 0.0) -> dict:
    """Traffic light of one provider: ok / warning / critical, with the reasons. extra_lag: hours
    added to the freshness limits, the station-count hour and the job age (a source that is slow by
    nature, or a European country fetched once a day)."""
    crit, warn, lines = [], [], []
    stamp = pd.Timestamp(now)
    f = fresh[(fresh["provider"] == prov) & (fresh["element"] == element)]
    if f.empty:
        crit.append(f"no {element} file in the window")
    else:
        lag = float(f.sort_values("run")["lag_h"].iloc[-1])
        lines.append(f"newest {element}: {lag:.1f} h old")
        if lag > 6 + extra_lag:
            crit.append(f"newest {element} file {lag:.1f} h old")
        elif lag > 3 + extra_lag:
            warn.append(f"newest {element} file {lag:.1f} h old")
    t = (stamp - pd.Timedelta(hours=3 + extra_lag)).floor("h")
    h = hourly[(hourly["provider"] == prov) & (hourly["element"] == element) & (hourly["time"] == t)]
    if not h.empty and pd.notna(h["n_v3"].iloc[0]):
        n, base = int(h["n_v3"].iloc[0]), h["baseline"].iloc[0]
        lines.append(f"{element} {t:%d %H}Z: {n} st. (median {base:.0f})")
        r = h["ratio"].iloc[0]
        if pd.notna(r) and r < 0.5:
            crit.append(f"{element} stations {n} < 50 % of median")
        elif pd.notna(r) and r < 0.8:
            warn.append(f"{element} stations {n} < 80 % of median")
    if not jobs.empty:
        j = jobs[jobs["provider"] == prov]
        okh = j[j["ok"] & j["what"].isin(["hourly", "catchup"])]
        if not okh.empty:
            age = (stamp - okh["end"].max()).total_seconds() / 3600
            lines.append(f"last ok hourly step: {age:.1f} h ago")
            if age > 3 + extra_lag:
                crit.append(f"no ok hourly step for {age:.1f} h")
        day = j[j["start"] >= stamp - pd.Timedelta(hours=24)]
        nf, nr = int((~day["ok"]).sum()), int(day["retry"].sum())
        lines.append(f"24 h: {nf} failed steps, {nr} retries")
        if nf:
            warn.append(f"{nf} failed steps in 24 h")
    a = [x for x in alerts if prov in x or x.split(":")[-1].strip().startswith(prov)]
    if a:
        limit = now - dt.timedelta(hours=ALERT_RECENT_H)
        last = max((t for t in map(alert_time, a) if t), default=now)
        if last >= limit:
            crit.append(f"{len(a)} ALERTs, last {last:%d %H:%M}Z")
        else:
            warn.append(f"{len(a)} old ALERTs, last {last:%d %H:%M}Z")
    level = "critical" if crit else "warning" if warn else "ok"
    return {"provider": prov, "level": level, "reasons": crit + warn, "lines": lines}


def write_index(out: Path, staging: Path, now: dt.datetime, status: list[dict],
                sections: list[tuple[str, list[str]]], alerts: list[str], pws_status: dict | None = None,
                eu_status: list[dict] | None = None) -> Path:
    colors = {"ok": "#0aac23", "warning": "#fbb315", "critical": "#dc3c3d"}
    icons = {"ok": "&#10003;", "warning": "!", "critical": "&#10007;"}
    rows = "".join(
        f"<tr><td><span class='dot' style='background:{colors[s['level']]}'>{icons[s['level']]}</span>"
        f" <b>{html.escape(s['provider'])}</b></td><td>{s['level']}</td>"
        f"<td>{'<br>'.join(html.escape(x) for x in s['reasons']) or '&ndash;'}</td>"
        f"<td>{'<br>'.join(html.escape(x) for x in s['lines'])}</td></tr>" for s in status)
    nav = " &middot; ".join(f"<a href='#{t.split()[0].lower()}'>{html.escape(t)}</a>" for t, _ in sections)
    def status_table(items):
        return "<table><tr><th>stream</th><th>level</th><th>why</th><th>facts</th></tr>" + "".join(
            f"<tr><td><span class='dot' style='background:{colors[x['level']]}'>{icons[x['level']]}</span>"
            f" <b>{html.escape(x['provider'])}</b></td><td>{x['level']}</td>"
            f"<td>{'<br>'.join(html.escape(r) for r in x['reasons']) or '&ndash;'}</td>"
            f"<td>{'<br>'.join(html.escape(r) for r in x['lines'])}</td></tr>" for x in items) + "</table>"
    pre = {"PWS (private weather stations)": (
        "<p class='sub'>Private weather stations (Netatmo, SVV, Bergen, Luftambulanse, Holfuy, Cordulus) "
        "from the MET Nordic station files; shown apart from the other streams.</p>"
        + (status_table([pws_status]) if pws_status else "")),
        "Europe (lower-priority national streams)": (
        "<p class='sub'>National streams outside the Nordic countries (data under eu/&lt;nation&gt;/), "
        "run in the low-priority eu cycles; shown apart from the Nordic streams.</p>"
        + (status_table(eu_status) if eu_status else ""))}
    body = "".join(
        f"<h2 id='{t.split()[0].lower()}'>{html.escape(t)}</h2>{pre.get(t, '')}"
        f"<div class='{'maps' if t in ('Maps', 'PWS (private weather stations)', 'Europe (lower-priority national streams)') else ''}'>"
        + "".join(f"<a href='{n}'><img src='{n}' alt='{html.escape(n)}' loading='lazy'></a>" for n in imgs)
        + "</div>"
        for t, imgs in sections)
    al = ("<h2>ALERT</h2><pre>" + html.escape("\n".join(alerts)) + "</pre>") if alerts else ""
    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="900">
<title>CASE v3 monitor</title>
<style>
body{{font-family:system-ui,sans-serif;margin:24px;color:#191919;background:#f9f9f9}}
h1{{margin:0 0 4px}} h2{{margin-top:32px;border-bottom:1px solid #ddd;padding-bottom:4px}}
.sub{{color:#666}} table{{border-collapse:collapse;background:#fff}}
td,th{{padding:6px 12px;border-bottom:1px solid #eee;text-align:left;vertical-align:top;font-size:14px}}
.dot{{display:inline-block;width:20px;height:20px;border-radius:50%;color:#fff;text-align:center;
font-weight:bold;line-height:20px}} img{{max-width:100%;display:block;margin:12px 0;background:#fff}}
.maps a{{display:inline-block;width:49%;vertical-align:top}} .maps img{{width:100%}} pre{{background:#fff;padding:8px}}
</style></head><body>
<h1>CASE v3 monitor</h1>
<div class="sub">feedcase &middot; updated {now:%Y-%m-%d %H:%M} UTC &middot; page reloads every 15 min &middot; {nav}</div>
<h2 id="status">Status</h2>
<table><tr><th>provider</th><th>level</th><th>why</th><th>facts</th></tr>{rows}</table>
{al}{body}
</body></html>
"""
    staging.mkdir(parents=True, exist_ok=True)
    tmp = staging / "index.html.part"
    tmp.write_text(page, encoding="utf-8")
    final = out / "index.html"
    os.replace(tmp, final)
    return final


def run_monitor(cfg: Config, now: dt.datetime | None = None) -> list[Path]:
    now = (now or dt.datetime.now(dt.timezone.utc)).replace(tzinfo=None)
    s = MonitorSettings.from_config(cfg)
    st, out = s.staging_dir, s.out_dir
    written: list[Path] = []

    hourly = add_ratio(update_hourly_counts(cfg, s, now), ["provider", "element"], hour_of_day=True)
    daily = add_ratio(update_daily_counts(cfg, s, now), ["provider", "element", "window"],
                      hour_of_day=False)
    jobs = read_jobs(cfg, s, now)
    cmp = read_compare(cfg, s, now)
    fresh = update_freshness(cfg, s, hourly, now)
    alerts = read_alerts(cfg, now)
    log.info("monitor: %d hourly, %d daily counts, %d job steps, %d compare rows",
             len(hourly), len(daily), len(jobs), len(cmp))

    status = [provider_status(p, hourly, jobs, fresh, alerts, now) for p in s.providers]
    limits = {**CYCLE_MAX_AGE_H, **(cfg.get("monitor", "cycle_max_age_h", {}) or {})}
    status.append(cycle_status(jobs, unfinished_jobs(cfg, now, tuple(limits)), now, limits))
    written.append(plots.status_figure(status, st, out, "status.png"))

    # B heatmaps
    hstart = pd.Timestamp(now - dt.timedelta(days=s.hourly_window_days))
    dstart = pd.Timestamp(now.date() - dt.timedelta(days=s.daily_window_days))
    heat = []
    for p, pre in s.providers.items():
        h = hourly[(hourly["provider"] == p) & (hourly["time"] >= hstart)]
        els = [e for e in s.hourly_elements if h[h["element"] == e]["n_v3"].notna().any()]
        heat.append(plots.heatmap(h, els or s.hourly_elements, "time", "element",
                                  f"{pre}: hourly files, last {s.hourly_window_days} days",
                                  st, out, f"heat_hourly_{p}.png", hourly=True))
        d = daily[(daily["provider"] == p) & (daily["date"] >= dstart)].copy()
        d["row"] = d["element"] + d["window"].map(lambda w: f" {w}" if w else "")
        rows = [r for r in dict.fromkeys(d.sort_values(["element", "window"])["row"])
                if d[d["row"] == r]["n_v3"].notna().any()]
        heat.append(plots.heatmap(d, rows or ["RR"], "date", "row",
                                  f"{pre}: daily files, last {s.daily_window_days} days",
                                  st, out, f"heat_daily_{p}.png", hourly=False))
    written += heat

    # C CASE v3 vs CASE v2
    v2 = [plots.v3_v2_lines(hourly[hourly["time"] >= hstart], [x for x in V2_HOURLY if x[0] in s.providers],
                            "time", "Stations per hourly file: CASE v3 and CASE v2", st, out, "v2v3_hourly.png"),
          plots.v3_v2_lines(daily[daily["date"] >= dstart], [x for x in V2_DAILY if x[0] in s.providers],
                            "date", "Stations per daily file: CASE v3 and CASE v2", st, out, "v2v3_daily.png"),
          plots.compare_history(cmp, CMP_SERIES, st, out, "compare_history.png")]
    written += v2

    # D, E
    eu = [pv for pv in cfg.providers if cfg.nation(pv)]
    mainjobs = jobs[~jobs["provider"].isin(["pws"] + eu) & ~jobs["cycle"].str.startswith(("eu_", "it_"))] if len(jobs) else jobs
    ops = [plots.jobs_figure(mainjobs, s.expected_jobs,
                             st, out, "jobs.png"),
           plots.freshness_figure(fresh, "TA", st, out, "freshness_TA.png"),
           plots.freshness_figure(fresh, "RR_1", st, out, "freshness_RR_1.png")]
    written += ops

    # F maps, G elevation and fylker
    geo = load_geo(cfg.get("monitor", "naturalearth_dir"), cfg.get("monitor", "fylker_shp"))
    bands = [float(x) for x in cfg.get("monitor", "elevation_bands", BANDS)]
    labels = band_labels(bands)
    maps, extra = [], []
    T = (now - dt.timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    D = now.date() - dt.timedelta(days=1)

    def stations(kind, el, when, v2root=False, window=""):
        frames = []
        for p, pre in s.providers.items():
            if kind == "hour01":
                name = f"{pre}_{el}_{when:%Y%m%d%H}.txt"
                folder = (s.v2_raw / "hour01" / f"{when:%Y/%m/%d}") if v2root else cfg.folder("hour01", when)
            else:
                w = window(p) if callable(window) else window
                name = f"{pre}_{el}{'_' + w if w else ''}_{when:%Y%m%d}.txt"
                folder = (s.v2_raw / "day" / f"{when:%Y/%m/%d}") if v2root else cfg.folder("day", when)
            df = read_stations(folder / name)
            if df is not None:
                frames.append(df.assign(provider=p))
        out = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
            columns=["sourceId", "lon", "lat", "z", "value", "provider"])
        out["band"] = to_band(out["z"], bands)
        out["fylke"] = geo.fylke_of(out["lon"].to_numpy(float), out["lat"].to_numpy(float))
        return out

    rrwin = lambda p: "06to06" if p == "dmi" else ""  # noqa: E731
    sets = {
        f"TA {T:%d %b %H} UTC": (stations("hour01", "TA", T),
                                 stations("hour01", "TA", T, v2root=True) if s.v2_raw else None),
        f"RR_1 {T:%d %b %H} UTC": (stations("hour01", "RR_1", T),
                                   stations("hour01", "RR_1", T, v2root=True) if s.v2_raw else None),
        f"daily RR {D:%d %b}": (stations("day", "RR", D, window=rrwin),
                                stations("day", "RR", D, v2root=True, window=rrwin) if s.v2_raw else None),
    }
    (ta3, ta2), (_, _), (rr3, rr2) = sets.values()
    maps.append(plots.map_coverage(ta3, ta2, f"TA {T:%Y-%m-%d %H} UTC: CASE v3 vs CASE v2", geo,
                                   st, out, "map_coverage_TA.png"))
    maps.append(plots.map_coverage(rr3, rr2, f"Daily RR {D}: CASE v3 vs CASE v2 (DMI: 06to06)", geo,
                                   st, out, "map_coverage_RR.png"))
    maps.append(plots.map_values(ta3, f"TA {T:%Y-%m-%d %H} UTC (CASE v3)", "°C", geo, st, out,
                                 "map_values_TA.png", cmap="RdBu_r", center=0.0))
    maps.append(plots.map_values(rr3, f"Daily RR {D} (CASE v3; DMI: 06to06)", "mm", geo, st, out,
                                 "map_values_RR.png", cmap="Blues", vmin=0,
                                 vmax=max(5.0, float(rr3["value"].quantile(0.98)) if rr3["value"].notna().any() else 5.0)))
    hours = 24 * s.hourly_window_days
    for el in ("TA", "RR_1"):
        av = availability(cfg, s, el, T, hours)
        maps.append(plots.map_availability(
            av, f"{el}: share of the last {s.hourly_window_days} days with a value (to {T:%d %b %H} UTC)",
            geo, st, out, f"map_avail_{el}.png"))

    # elevation bands (Norway = stations inside a fylke; Nordic = every provider)
    regions = {}
    nor = geo.norway()
    if nor is not None:
        regions["Norway"] = nor
    ctry = geo.countries()
    if ctry:
        import shapely
        regions["Nordic"] = shapely.union_all(list(ctry.values()))
    hyps = hypsometry(cfg.get("dem", "file"), regions, bands, s.cache_dir / "hypsometry.csv")

    def land(region):
        h = hyps[hyps["region"] == region]
        return h.set_index("band")["share"] if len(h) else None

    def only_no(d):
        return None if d is None else d[d["fylke"].notna()]
    no_panels = [(k, only_no(a), only_no(b)) for k, (a, b) in sets.items()]
    extra.append(plots.elevation_figure(no_panels, land("Norway"), labels,
                                        "Norway: stations per elevation band (stations inside a fylke)",
                                        st, out, "elevation_norway.png"))
    extra.append(plots.elevation_figure([(k, a, b) for k, (a, b) in sets.items()], land("Nordic"),
                                        labels, "All providers: stations per elevation band",
                                        st, out, "elevation_all.png"))
    if geo.fylker:
        fnames = [f.name for f in geo.fylker]
        extra.append(plots.fylke_figure(no_panels, fnames, "Norway: stations per fylke",
                                        st, out, "fylker.png"))
        extra.append(plots.map_fylke_density(
            no_panels[0][1].groupby("fylke").size().rename("n").reset_index(), geo,
            f"TA stations per 1000 km² ({T:%d %b %H} UTC, CASE v3)", st, out, "map_fylke_TA.png"))
    written += maps + extra

    # PWS: separate section, own figures (never mixed with the other streams)
    from . import pws as pwsmon
    try:
        pws_written, pws_status = pwsmon.figures(cfg, s, geo, hyps, bands, now, jobs)
    except Exception as exc:                     # the PWS section must not stop the page
        log.exception("monitor: PWS section failed: %s", exc)
        pws_written, pws_status = [], {"provider": "pws", "level": "critical",
                                       "reasons": [f"monitor PWS section failed: {exc}"], "lines": []}
    written += pws_written

    # Europe: separate section, own figures (never mixed with the Nordic streams)
    from . import europe
    try:
        eu_written, eu_status = europe.figures(cfg, s, geo, now, jobs, provider_status)
    except Exception as exc:
        log.exception("monitor: Europe section failed: %s", exc)
        eu_written, eu_status = [], [{"provider": "europe", "level": "critical",
                                      "reasons": [f"monitor Europe section failed: {exc}"], "lines": []}]
    written += eu_written

    def names(ps):
        return [p.name for p in ps]
    sections = [("Overview", ["status.png"]),
                ("Completeness (heatmaps)", names(heat)),
                ("CASE v2 comparison", names(v2)),
                ("Jobs and freshness", names(ops)),
                ("Elevation and fylker", names(extra)),
                ("Maps", names(maps))]
    if pws_status:
        sections.append(("PWS (private weather stations)", names(pws_written)))
    if eu_status:
        sections.append(("Europe (lower-priority national streams)", names(eu_written)))
    written.append(write_index(out, st, now, status, sections, alerts, pws_status, eu_status))
    return written


def main(argv: list[str] | None = None) -> int:
    import sys
    args = argv if argv is not None else sys.argv[1:]
    cfg = load_config(args[0] if args else "config/case_v3_storeB.toml")
    cfg.setup_tmp()
    for p in run_monitor(cfg):
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
