"""feedcase monitor: counts (missing vs empty files, incremental store), summary and
comparison parsers, status levels, and a full run that draws every figure."""

import datetime as dt
from pathlib import Path

import pandas as pd
import pytest

from feedcase.config import load_config
from feedcase.monitor.run import provider_status, run_monitor
from feedcase.monitor.store import (MonitorSettings, count_stations, parse_compare_text,
                                    parse_summary_line, update_hourly_counts)
from feedcase.names import daily_path, hourly_path
from feedcase.stationfile import Row, write_station_file

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
NOW = dt.datetime(2026, 12, 20, 12, 10)


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    v2 = tmp_path / "case_real_v2"
    (v2 / "raw").mkdir(parents=True)
    m = c.sections["monitor"]
    m.update(out_dir=str(tmp_path / "lab/case3_monitor"), staging_dir=str(tmp_path / "lab/.tmp"),
             cache_dir="{root}/monitor", hourly_window_days=2, daily_window_days=5,
             baseline_days=3, jobs_days=3, compare_days=3)
    c.sections["compare"]["v2_root"] = str(v2)
    m["naturalearth_dir"] = str(tmp_path / "no_naturalearth")
    m["fylker_shp"] = str(make_fylker(tmp_path))
    c.sections["dem"]["file"] = str(tmp_path / "no_dem.nc")
    return c


def make_fylker(tmp_path):
    """Two square 'fylker' in lon/lat, as the 2024 file (fields used by the monitor)."""
    import shapefile
    p = tmp_path / "geo" / "fylker2024"
    p.parent.mkdir(parents=True)
    with shapefile.Writer(str(p), shapeType=shapefile.POLYGON) as w:
        w.field("fylkesnumm", "C"); w.field("fylkesnavn", "C"); w.field("SHAPE_Area", "N", decimal=1)
        w.poly([[[4.5, 59.5], [4.5, 60.5], [6.0, 60.5], [6.0, 59.5], [4.5, 59.5]]])
        w.record("46", "Vestland", 1.0e10)
        w.poly([[[6.0, 60.5], [6.0, 62.0], [8.0, 62.0], [8.0, 60.5], [6.0, 60.5]]])
        w.record("34", "Innlandet - Test", 2.0e10)
    return p.with_suffix(".shp")


def rows(n, value=1.0):
    return [Row.from_values(f"X{i}", 5 + i * 0.1, 60 + i * 0.05, 10, value) for i in range(n)]


def test_count_missing_empty_and_lines(tmp_path):
    assert count_stations(tmp_path / "none.txt") is None
    (tmp_path / "e.txt").write_text("")
    assert count_stations(tmp_path / "e.txt") == 0
    write_station_file(tmp_path / "f.txt", rows(3))
    assert count_stations(tmp_path / "f.txt") == 3


def test_parse_summary_line():
    line = ("2026-12-19T10:04:05 2026-12-19T10:08:10 hourly rc=1 "
            "frost[hourly 2026-12-19T08..2026-12-19T10]=ok/req12/retry1/files33/lines9000/240s "
            "dmi[hourly 2026-12-19T08..2026-12-19T10]=FAIL/req3/retry0/files0/lines0/2s")
    steps = parse_summary_line(line)
    assert [s["provider"] for s in steps] == ["frost", "dmi"]
    assert steps[0]["what"] == "hourly" and steps[0]["retry"] == 1 and steps[0]["ok"]
    assert not steps[1]["ok"] and steps[0]["secs"] == 245 and steps[0]["rc"] == 1
    assert parse_summary_line("2026-12-19T01:30:00 2026-12-19T01:31:00 monthly rc=0")[0]["provider"] == ""
    assert parse_summary_line("garbage") == []


def test_parse_compare_text():
    text = ("frost    hour01 TA                  24   16000     200    8000      150   5.300    116  "
            "5/30/0/190  0\nsmhi     hour01 TA   0 0 0 0 0   0.000 0  0/0/24/0  24\n")
    r = parse_compare_text(text)
    assert r[0]["prov"] == "frost" and r[0]["unknown"] == 190 and r[0]["max"] == 5.3
    assert r[1]["nofile"] == 24


def test_hourly_store_incremental(cfg):
    s = MonitorSettings.from_config(cfg)
    t = dt.datetime(2026, 12, 20, 10)
    write_station_file(hourly_path(cfg, "frost", "TA", t), rows(5))
    df = update_hourly_counts(cfg, s, NOW)
    got = df[(df["time"] == pd.Timestamp(t)) & (df["provider"] == "frost") & (df["element"] == "TA")]
    assert int(got["n_v3"].iloc[0]) == 5 and pd.isna(got["n_v2"].iloc[0])
    miss = df[(df["provider"] == "fmi") & (df["element"] == "TA")]
    assert miss["n_v3"].isna().all()          # missing file = empty cell
    assert (s.cache_dir / "hour01_202612.csv").is_file()
    # old counts are not redone: change an old file, the stored count stays
    old = dt.datetime(2026, 12, 18, 3)
    write_station_file(hourly_path(cfg, "frost", "TA", old), rows(2))
    s.recount_hours = 1
    df = update_hourly_counts(cfg, s, NOW)
    o = df[(df["time"] == pd.Timestamp(old)) & (df["provider"] == "frost") & (df["element"] == "TA")]
    assert pd.isna(o["n_v3"].iloc[0])
    s.recount_hours = 72
    df = update_hourly_counts(cfg, s, NOW)
    o = df[(df["time"] == pd.Timestamp(old)) & (df["provider"] == "frost") & (df["element"] == "TA")]
    assert int(o["n_v3"].iloc[0]) == 2


def test_bands_and_fylker(cfg):
    from feedcase.monitor.geo import band_labels, load_geo, to_band
    b = [0, 100, 300]
    assert band_labels(b) == ["0–100", "100–300", ">300"]
    got = list(to_band([-5, 50, 100, 299, 1500, None], b))
    assert got[:5] == ["0–100", "0–100", "100–300", "100–300", ">300"] and pd.isna(got[5])
    geo = load_geo(None, cfg.sections["monitor"]["fylker_shp"])
    assert [f.name for f in geo.fylker] == ["Innlandet", "Vestland"]
    assert geo.fylke_of([5.0, 7.0, 6.02, 20.0], [60.0, 61.0, 60.0, 60.0]) == \
        ["Vestland", "Innlandet", "Vestland", None]


def test_status_levels():
    now = NOW
    t = pd.Timestamp(now - dt.timedelta(hours=3)).floor("h")
    hourly = pd.DataFrame({"time": [t], "provider": ["frost"], "element": ["TA"],
                           "n_v3": [300], "baseline": [1000.0], "ratio": [0.3]})
    fresh = pd.DataFrame({"run": [pd.Timestamp(now)], "provider": ["frost"], "element": ["TA"],
                          "newest": [t], "lag_h": [1.5]})
    jobs = pd.DataFrame(columns=["provider", "ok", "what", "end", "start", "retry"])
    s = provider_status("frost", hourly, jobs, fresh, [], now)
    assert s["level"] == "critical" and "50 %" in s["reasons"][0]
    hourly["ratio"] = 0.95
    assert provider_status("frost", hourly, jobs, fresh, [], now)["level"] == "ok"
    fresh["lag_h"] = 4.0
    assert provider_status("frost", hourly, jobs, fresh, [], now)["level"] == "warning"


def test_full_run_draws_everything(cfg, tmp_path):
    v2raw = Path(cfg.sections["compare"]["v2_root"]) / "raw"
    t = dt.datetime(2026, 12, 18, 0)
    while t <= dt.datetime(2026, 12, 20, 11):
        for prov, n in (("frost", 20), ("fmi", 8), ("dmi", 5)):
            for el in ("TA", "RR_1"):
                p = hourly_path(cfg, prov, el, t)
                write_station_file(p, rows(n - (t.hour == 5), value=t.hour - 5))
                if prov == "frost" and el == "TA":
                    q = v2raw / "hour01" / f"{t:%Y/%m/%d}" / p.name
                    write_station_file(q, rows(n - 3))
        t += dt.timedelta(hours=1)
    for k in range(6):
        d = dt.date(2026, 12, 14 + k)
        write_station_file(daily_path(cfg, "frost", "RR", d), rows(15, 2.0))
        write_station_file(daily_path(cfg, "dmi", "RR", d, "06to06"), rows(4, 1.0))
    log = Path(cfg.paths["root"]) / "log"
    log.mkdir(parents=True)
    (log / "summary_202612.txt").write_text(
        "2026-12-20T10:04:00 2026-12-20T10:08:00 hourly rc=0 "
        "frost[hourly 2026-12-20T08..2026-12-20T10]=ok/req12/retry1/files33/lines9000/240s\n"
        "2026-12-20T11:04:00 2026-12-20T11:06:00 hourly rc=1 "
        "dmi[hourly 2026-12-20T09..2026-12-20T11]=FAIL/req3/retry0/files0/lines0/2s\n")
    cmpdir = Path(cfg.paths["root"]) / "compare/2026/12"
    cmpdir.mkdir(parents=True)
    (cmpdir / "compare_20261218.txt").write_text(
        "frost    hour01 TA 24 16000 200 8000 150 5.300 116  5/30/0/190  0\n")
    # PWS daily and monthly files (separate section)
    for k in range(1, 6):
        d = dt.date(2026, 12, 20) - dt.timedelta(days=k)
        for el in ("TAM_00to00", "RR_06to06", "TAX_18to18"):
            p = Path(cfg.folder("day", d)) / f"pws_Nordic_{el}_{d:%Y%m%d}.txt"
            write_station_file(p, [Row.from_values(f"PWS{i}:{3 if i < 8 else 10}", 10 + i * 0.1, 61, 100 * i, 1.5)
                                   for i in range(10)])
    mp = Path(cfg.paths["root"]) / "raw/month/2026/pws_Nordic_TAM_00to00_202611.txt"
    write_station_file(mp, [Row.from_values("PWS1:3", 10, 61, 5, 1.0), Row.from_values("PWS2:9", 11, 62, 5, 1.0)])
    (log / "summary_202612.txt").write_text((log / "summary_202612.txt").read_text()
        + "2026-12-20T07:25:00 2026-12-20T07:26:00 daily rc=0 "
          "pws[daily 2026-12-18..2026-12-20]=ok/req0/retry0/files21/lines900/60s\n")
    written = run_monitor(cfg, NOW)
    out = Path(cfg.sections["monitor"]["out_dir"])
    names = {p.name for p in written}
    for n in ("index.html", "status.png", "heat_hourly_frost.png", "heat_daily_dmi.png",
              "v2v3_hourly.png", "compare_history.png", "jobs.png", "freshness_TA.png",
              "map_coverage_TA.png", "map_values_RR.png", "map_avail_RR_1.png",
              "elevation_norway.png", "elevation_all.png", "fylker.png", "map_fylke_TA.png",
              "pws_daily.png", "pws_history.png", "pws_map_prid.png", "pws_map_TAM.png", "pws_map_RR.png",
              "pws_elevation.png", "pws_fylker.png", "pws_map_fylke.png"):
        assert n in names and (out / n).stat().st_size > 0
    page = (out / "index.html").read_text()
    assert "heat_hourly_smhi.png" in page and "CASE v3 monitor" in page
    assert "PWS (private weather stations)" in page and "heat_hourly_pws" not in page
    assert "Europe (lower-priority national streams)" in page and "eu_jobs.png" in page and "eu_map_density_RR_1.png" in page and "eu_map_RR.png" in page
    assert "src='heat_hourly_lt.png'" not in page and "eu_heat_hourly_lt.png" in page
    assert all(ord(ch) < 128 for ch in page)
    assert (Path(cfg.paths["root"]) / "monitor/pws_day_202612.csv").is_file()
    assert not list(Path(cfg.sections["monitor"]["staging_dir"]).glob("*.part*"))
    run_monitor(cfg, NOW + dt.timedelta(hours=2))   # second run on the stored tables


def test_jobs_figure_all_cycles(tmp_path):
    """Every cycle has a fixed colour (the eu and it cycles crashed the Europe jobs figure, 30 Dec 2026)."""
    import pandas as pd
    from feedcase.cycle import CYCLES
    from feedcase.monitor import plots
    t0 = pd.Timestamp("2026-12-30 10:00")
    jobs = pd.DataFrame([{"start": t0 + pd.Timedelta(minutes=5 * i), "cycle": c, "secs": 60.0, "rc": 0,
                          "provider": "italiameteo", "retry": 0, "ok": True} for i, c in enumerate(CYCLES)])
    assert set(CYCLES) <= set(plots.CYCLE_COLOR)
    (tmp_path / "st").mkdir()
    (tmp_path / "out").mkdir()
    assert plots.jobs_figure(jobs, 100, tmp_path / "st", tmp_path / "out", "eu_jobs.png").name == "eu_jobs.png"


def test_density_table(tmp_path):
    """Country density: European streams by stream country, Nordic streams point in country."""
    import datetime as dt
    from shapely.geometry import box
    from feedcase.config import load_config
    from feedcase.monitor.europe import density_table
    from feedcase.stationfile import Row, update_station_file
    from feedcase.names import hourly_path
    cfg = load_config(ROOT / "config" / "case_v3_storeB.toml")
    cfg.override_paths([f"root={tmp_path}/case_real_v3"])
    T = dt.datetime(2026, 12, 30, 9)
    update_station_file(hourly_path(cfg, "italiameteo", "TA", T),
                        [Row.from_values(f"IT{k}", 9 + k / 10, 45, 100, 5.0) for k in range(4)])
    update_station_file(hourly_path(cfg, "frost", "TA", T), [Row.from_values("A", 10.0, 60.0, 1, 1.0)])
    update_station_file(hourly_path(cfg, "smhi", "TA", T), [Row.from_values("B", 10.001, 60.002, 1, 1.0),
                                                              Row.from_values("C", 15.0, 60.0, 1, 1.0),
                                                              Row.from_values("S", 15.0, 78.0, 1, 1.0)])

    class Geo:
        def countries_by_name(self, names):
            from shapely.geometry import MultiPolygon
            # "Italy" with an overseas part (as Natural Earth's France): cut off
            return {"italy": MultiPolygon([box(6, 36, 19, 47), box(-55, 2, -51, 6)])}

        def countries(self):
            from shapely.geometry import MultiPolygon
            # Norway with "Svalbard" (cut off: its station does not count)
            return {"Norway": MultiPolygon([box(4, 58, 12, 71), box(10, 77, 20, 80)]),
                    "Sweden": box(12.0001, 55, 24, 69)}
    t, shapes = density_table(cfg, Geo(), {"italiameteo": "italiameteo_Italy"}, "TA", T)
    n = dict(zip(t["country"], t["stations"]))
    assert n == {"italy": 4, "norway": 1, "sweden": 1}     # A and B are the same place
    assert set(t["group"]) == {"europe", "nordic"} and (t["density"] > 0).all()
    assert shapes["norway"].bounds[3] <= 71.5
    assert shapes["italy"].bounds[0] >= 6


def test_status_extra_lag():
    """A stream whose source is slow (Met Office, files ~2 h late) is not a warning for that alone."""
    from feedcase.monitor.run import provider_status
    now = dt.datetime(2026, 12, 30, 12, 12)
    fresh = pd.DataFrame({"provider": ["ukmo"], "element": ["TA"], "run": [now], "lag_h": [3.9]})
    hourly = pd.DataFrame(columns=["provider", "element", "time", "n_v3", "baseline", "ratio"])
    assert provider_status("ukmo", hourly, pd.DataFrame(), fresh, [], now)["level"] == "warning"
    assert provider_status("ukmo", hourly, pd.DataFrame(), fresh, [], now, extra_lag=2)["level"] == "ok"
    fresh["lag_h"] = 8.5
    assert provider_status("ukmo", hourly, pd.DataFrame(), fresh, [], now, extra_lag=2)["level"] == "critical"


def test_europe_stream_styles(tmp_path):
    """Streams drawn together: the same colour only within a nation (Poland shares Italy's and the Netherlands Latvia's, all 7 are in use), and then
    another marker and hatch.
    The jobs figure works with more streams than validated colours."""
    from feedcase.monitor import plots
    from feedcase.monitor.europe import eu_providers
    c = load_config(CONFIG)
    provs = list(eu_providers(c))
    assert len(provs) > len(plots.SERIES)
    for i, p in enumerate(provs):
        assert p in plots.PROVIDER_COLOR
        for q in provs[:i]:
            a, b = plots.provider_style(p), plots.provider_style(q)
            if a[0] == b[0]:
                assert c.nation(p) == c.nation(q) or {p, q} in ({"imgw", "italiameteo"}, {"knmi", "lv"}), (p, q)
                assert a[1] != b[1] and a[2] != b[2], (p, q)
    t = pd.Timestamp("2026-12-30 09:09")
    jobs = pd.DataFrame([{"start": t, "cycle": "eu_hourly", "secs": 60.0, "rc": 0, "provider": p,
                          "ok": p != "sepa", "retry": 1} for p in provs])
    (tmp_path / "st").mkdir()
    (tmp_path / "out").mkdir()
    assert plots.jobs_figure(jobs, 100, tmp_path / "st", tmp_path / "out", "eu_jobs.png").is_file()


def test_eu_daily_rr(tmp_path):
    """Europe RR map: 06to06 window files, DWD's official daily file first; UK 09to09 never used."""
    import datetime as dt
    from feedcase.config import load_config
    from feedcase.monitor.europe import daily_rr
    from feedcase.names import daily_path
    from feedcase.stationfile import Row, update_station_file
    cfg = load_config(ROOT / "config" / "case_v3_storeB.toml")
    cfg.override_paths([f"root={tmp_path}/case_real_v3"])
    D = dt.date(2026, 12, 29)
    put = lambda p, w, n: update_station_file(daily_path(cfg, p, "RR", D, w),  # noqa: E731
                                              [Row.from_values(f"{p}{k}", 10, 50, 1, 1.0) for k in range(n)])
    put("dwd", None, 5)
    put("dwd", "06to06", 3)
    put("ukmo", "09to09", 7)
    put("ukmo", "06to06", 2)
    put("lt", "06to06", 4)
    rr = daily_rr(cfg, {"dwd": "dwd_Germany", "ukmo": "ukmo_UK", "lt": "lt_Lithuania"}, D)
    assert rr.groupby("provider").size().to_dict() == {"dwd": 5, "lt": 4, "ukmo": 2}


def test_alerts_old_and_recent(cfg):
    """ALERT lines: critical for 3 h, then a warning, gone after 24 h."""
    from feedcase.monitor.store import read_alerts
    log = Path(cfg.paths["root"]) / "log"
    log.mkdir(parents=True)
    (log / "ALERT_20261219.txt").write_text(
        "2026-12-19T03:04 frost PR: 0 stations in the last 3 hourly runs\n"
        "2026-12-19T18:04 frost PR: 0 stations in the last 3 hourly runs\n")
    t = pd.Timestamp("2026-12-19 18:00")
    none = pd.DataFrame(columns=["provider", "element", "time"])
    jobs = pd.DataFrame(columns=["provider", "ok", "what", "end", "start", "retry"])
    fresh = pd.DataFrame({"run": [t], "provider": ["frost"], "element": ["TA"], "newest": [t], "lag_h": [1.0]})

    def level(now, prov="frost"):
        a = read_alerts(cfg, now)
        return len(a), provider_status(prov, none, jobs, fresh.assign(provider=prov), a, now)["level"]
    assert level(dt.datetime(2026, 12, 19, 18, 12)) == (2, "critical")
    assert level(dt.datetime(2026, 12, 19, 20, 12), "fmi") == (2, "ok")
    assert level(dt.datetime(2026, 12, 19, 22, 12)) == (2, "warning")
    assert level(dt.datetime(2026, 12, 20, 12, 12)) == (1, "warning")      # 03:04 is over 24 h old
    assert level(dt.datetime(2026, 12, 20, 18, 12)) == (0, "ok")


def test_cycle_status_killed_and_late(cfg):
    """As on 2 Jan 2027: daily jobs without a summary line, catch-up runs only skipped."""
    from feedcase.monitor.run import cycle_status
    from feedcase.monitor.store import read_jobs, unfinished_jobs
    log = Path(cfg.paths["root"]) / "log"
    (log / "2026/12").mkdir(parents=True)
    step = "[x]=ok/req1/retry0/files1/lines1/1s"
    (log / "summary_202612.txt").write_text(
        f"2026-12-20T00:25:00 2026-12-20T00:50:00 dailylate rc=0 frost{step}\n"
        f"2026-12-20T01:30:00 2026-12-20T01:31:00 monthly rc=0 monthly{step}\n"
        f"2026-12-19T20:25:03 2026-12-19T20:29:00 daily rc=0 frost{step}\n"
        "2026-12-20T07:25:00 2026-12-20T07:25:00 daily rc=0 -[lock]=skipped/req0/retry0/files0/lines0/0s\n"
        f"2026-12-20T00:40:00 2026-12-20T00:50:00 catchup rc=0 frost{step}\n"
        "2026-12-20T06:40:00 2026-12-20T06:40:00 catchup rc=0 -[lock]=skipped/req0/retry0/files0/lines0/0s\n"
        f"2026-12-20T11:49:00 2026-12-20T12:00:00 hourly rc=1 frost{step}\n")
    for n in ("20261219T202503_daily", "20261220T062503_daily", "20261220T072500_daily", "20261220T120400_hourly",
              "20261220T060000_eu_dwd", "20261219T062503_daily"):
        (log / f"2026/12/{n}.log").write_text("x")
    s = MonitorSettings.from_config(cfg)
    cycles = ("hourly", "catchup", "daily", "dailylate", "monthly")
    killed = unfinished_jobs(cfg, NOW, cycles)
    assert killed == [(dt.datetime(2026, 12, 20, 6, 25, 3), "daily")]   # not the running, old, skipped or eu ones
    st = cycle_status(read_jobs(cfg, s, NOW), killed, NOW)
    assert st["level"] == "warning"
    assert st["reasons"] == ["killed in 24 h: 1 daily", "catchup: no completed run for 11 h",
                             "daily: no completed run for 16 h"]
    st = cycle_status(read_jobs(cfg, s, NOW), [], NOW, {"catchup": 24, "daily": 24})
    assert st["level"] == "ok" and len(st["lines"]) == 5
