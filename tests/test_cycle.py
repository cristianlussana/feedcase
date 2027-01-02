"""Cycles: steps and spans, failures, locks, aggregation of touched days, alerts, logs."""

import datetime as dt
import json
import os
import time
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.cycle import Busy, Cycle, Lock, days_touched, run_cycle
from feedcase.names import hourly_path
from feedcase.stationfile import Row, write_station_file

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
NOW = dt.datetime(2026, 12, 12, 7, 25)


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


class FakeHttp:
    requests = 2
    retried = 1


class Fake:
    """Records calls; writes one hourly TA file per hour asked (to test aggregation)."""

    def __init__(self, cfg, name, calls, fail=False, stations=1):
        self.cfg, self.name, self.calls, self.fail, self.http = cfg, name, calls, fail, FakeHttp()
        self.stations = stations

    def _maybe_fail(self):
        if self.fail:
            raise RuntimeError(f"{self.name} is down")

    def hourly(self, a, b, *source):
        self.calls.append((self.name, "hourly", a, b, *source))
        self._maybe_fail()
        out, h = {}, a
        while h <= b:
            p = hourly_path(self.cfg, self.name, "TA", h)
            rows = [Row.from_values(f"X{k}", 10, 60, 1, 5.0) for k in range(self.stations)]
            write_station_file(p, rows)
            out[str(p)] = (len(rows), None)
            h += dt.timedelta(hours=1)
        return out

    def daily(self, *a):
        self.calls.append((self.name, "daily") + a)
        self._maybe_fail()
        return {}

    def hourly_products(self, a, b, period):
        self.calls.append((self.name, "hourly_products", period))
        return {}

    def recent(self, kind, lo, hi):
        self.calls.append((self.name, "recent", kind, lo, hi))
        self._maybe_fail()
        return {"mf_France_TA_2026121500.txt": (1, None)} if kind == "hourly" else {}

    def late(self, since):
        self.calls.append((self.name, "late", since))
        return self.hourly(since.replace(minute=0), since.replace(minute=0))

    def api(self, now):
        self.calls.append((self.name, "api", now))
        self._maybe_fail()
        return {}

    def changed(self, today):
        self.calls.append((self.name, "changed", today))
        self._maybe_fail()
        return {"knmi_Netherlands_TA_2026121512.txt": (48, None), "knmi_Netherlands_RR_08to08_20261215.txt": (190, None)}

    def check_saver(self, now):
        self.calls.append((self.name, "saver", now))
        return {}

    def archive(self, now, after):
        self.calls.append((self.name, "archive", now))
        after({"imgw_Poland_TA_2026090112.txt": (1, None), "imgw_Poland_RR_20261001.txt": (1, None)})
        return {}

    def latest_hour(self):
        self.calls.append((self.name, "latest-hour"))
        return {}

    def hourly_period(self, period):
        self.calls.append((self.name, period))
        return {}


def factories(calls, failing=(), stations=1):
    return {n: (lambda cfg, n=n: Fake(cfg, n, calls, n in failing, stations)) for n in ("frost", "fmi", "smhi", "dmi", "lt", "lv", "ee", "italiameteo", "dwd", "mf", "ukmo", "ea", "sepa", "imgw", "knmi")}


def test_days_touched():
    h = dt.datetime(2026, 12, 12, 6)
    assert days_touched([h], 6) == {dt.date(2026, 12, 12)}             # 06to06: D-1 07 .. D 06
    assert days_touched([h + dt.timedelta(hours=1)], 6) == {dt.date(2026, 12, 13)}
    assert days_touched([dt.datetime(2026, 12, 12, 0)], 0) == {dt.date(2026, 12, 11)}   # 00to00: D 01 .. D+1 00
    assert days_touched([dt.datetime(2026, 12, 12, 18)], 18) == {dt.date(2026, 12, 12)}


def test_hourly_cycle_steps_and_aggregation(cfg):
    calls = []
    rc = Cycle(cfg, "hourly", NOW, factories(calls)).run()
    assert rc == 0
    H = dt.datetime(2026, 12, 12, 7)
    assert ("frost", "hourly", H - dt.timedelta(hours=2), H) in calls
    assert ("fmi", "hourly", H - dt.timedelta(hours=2), H) in calls
    assert ("smhi", "latest-hour") in calls
    # hours 05, 06, 07 touch 06to06 of 12 Dec (05, 06) and 13 Dec (07): window files written
    # only 3 hours of 24: no window is complete, no daily file
    assert not list((Path(cfg.paths["root"]) / "raw/day").rglob("*.txt"))


def test_catchup_daily_dailylate_spans(cfg):
    calls = []
    Cycle(cfg, "catchup", NOW, factories(calls)).run()                  # 07 UTC: no SMHI
    H = dt.datetime(2026, 12, 12, 7)
    assert ("frost", "hourly", H - dt.timedelta(hours=71), H) in calls
    assert not [c for c in calls if c[0] == "smhi"]
    calls.clear()
    Cycle(cfg, "catchup", NOW.replace(hour=0, minute=40), factories(calls)).run()   # 00 UTC: SMHI latest-day
    assert ("smhi", "latest-day") in calls
    calls.clear()
    Cycle(cfg, "daily", NOW, factories(calls)).run()                    # 07 UTC: SMHI daily too
    D = dt.date(2026, 12, 12)
    assert ("frost", "daily", D - dt.timedelta(days=2), D) in calls
    assert ("fmi", "daily", D - dt.timedelta(days=3), D) in calls
    assert ("smhi", "daily", "latest-day") in calls
    calls.clear()
    Cycle(cfg, "daily", NOW.replace(hour=9), factories(calls)).run()    # 09 UTC: no SMHI daily
    assert not [c for c in calls if c[0] == "smhi"]
    calls.clear()
    Cycle(cfg, "dailylate", NOW.replace(hour=0), factories(calls)).run()
    assert ("frost", "daily", D - dt.timedelta(days=14), D - dt.timedelta(days=1)) in calls
    assert ("smhi", "daily", "latest-months") in calls


def test_aggregation_of_a_full_window(cfg):
    calls = []
    # catch-up over 72 h writes 72 hourly TA files -> complete windows get daily values
    Cycle(cfg, "catchup", NOW, factories(calls)).run()
    f = Path(cfg.paths["root"]) / "raw/day/2026/12/11/fmi_Finland_TAMRR_06to06_20261211.txt"
    assert f.read_text() == "sourceId;lon;lat;z;value\nX0;10;60;1;5\n"


def test_failure_does_not_stop_the_others(cfg):
    calls = []
    rc = Cycle(cfg, "hourly", NOW, factories(calls, failing=("frost",))).run()
    assert rc == 1
    assert [c[0] for c in calls] == ["fmi", "smhi", "dmi", "frost"]


def test_lock_wait(cfg, monkeypatch):
    """A cycle with a lock wait takes the lock when it is released, and gives up after the wait."""
    import feedcase.cycle as cy
    clock, naps = [0.0], []
    path = cfg.folder("run") / "cycle_hourly.lock"

    def sleep(s):
        naps.append(s)
        clock[0] += s
        if release and len(naps) == 3:
            path.unlink()
    monkeypatch.setattr(cy.time, "sleep", sleep)
    monkeypatch.setattr(cy.time, "monotonic", lambda: clock[0])
    release = False
    with Lock(cfg, "hourly", 75):
        with pytest.raises(Busy):
            with Lock(cfg, "hourly", 75, wait_minutes=1):
                pass
        assert sum(naps) == 60 and path.exists()     # the holder keeps its lock
        naps.clear()
        release = True
        with Lock(cfg, "hourly", 75, wait_minutes=20):
            assert len(naps) == 3 and path.exists()
        assert not path.exists()


def test_lock_wait_only_catchup():
    from pathlib import Path
    from feedcase.config import load_config
    c = load_config(Path(__file__).parents[1] / "config" / "case_v3_storeB.toml")
    assert c.get("cycle", "lock_wait_minutes") == {"catchup": 20}


def test_lock_busy_and_stale(cfg):
    with Lock(cfg, "hourly", 75):
        with pytest.raises(Busy):
            with Lock(cfg, "hourly", 75):
                pass
        with Lock(cfg, "daily", 75):                 # other group: free
            pass
    path = cfg.folder("run") / "cycle_hourly.lock"
    assert not path.exists()
    path.write_text("old job\n")
    old = time.time() - 80 * 60
    os.utime(path, (old, old))
    with Lock(cfg, "hourly", 75):                    # stale: removed and taken
        assert "pid" in path.read_text()


def test_run_cycle_log_summary_and_skip(cfg):
    calls = []
    rc = run_cycle(cfg, "daily", NOW, factories(calls))
    root = Path(cfg.paths["root"])
    assert rc == 0
    logs = list((root / "log").rglob("*_daily.log"))
    assert len(logs) == 1 and "cycle daily end, rc=0" in logs[0].read_text()
    line = (root / "log" / f"summary_{dt.datetime.now(dt.timezone.utc):%Y%m}.txt").read_text()
    assert " daily rc=0 " in line and "frost[daily 2026-12-10..2026-12-12]=ok/req2/retry1" in line
    cfg.sections["cycle"]["lock_wait_minutes"] = {}          # no real waiting here: test_lock_wait
    with Lock(cfg, "hourly", 75):
        assert run_cycle(cfg, "catchup", NOW, factories(calls)) == 0
    assert "lock]=skipped" in (root / "log" / f"summary_{dt.datetime.now(dt.timezone.utc):%Y%m}.txt").read_text()


def test_alert_after_three_empty_runs(cfg):
    calls = []
    for k in range(3):
        Cycle(cfg, "hourly", NOW + dt.timedelta(minutes=15 * k), factories(calls, failing=("fmi",))).run()
    alert = Path(cfg.paths["root"]) / "log" / "ALERT_20261212.txt"
    text = alert.read_text()
    assert "fmi TA: 0 stations in the last 3 hourly runs" in text
    assert "frost TA" not in text                    # frost wrote TA files
    assert "frost UU" in text                         # (the fake writes only TA)


def test_clean_logs(cfg):
    root = Path(cfg.paths["root"]) / "log" / "2026" / "08"
    root.mkdir(parents=True)
    old = root / "x.log"
    old.write_text("x")
    t = time.time() - 100 * 86400
    os.utime(old, (t, t))
    Cycle(cfg, "dailylate", NOW, factories([])).clean_logs()
    assert not old.exists() and not root.exists()


def test_cli_cycle_unknown_name(tmp_path):
    from feedcase.cli import main
    try:                                   # (the name is checked by the cycle since eu_<stream>, 1 Jan 2027)
        rc = main(["cycle", "weekly", "--config", str(CONFIG), "--path", f"root={tmp_path}/r"])
    except SystemExit as exc:
        rc = exc.code
    assert rc not in (0, None)
    assert not (tmp_path / "r" / "log").exists()         # no log or summary for an unknown name


def test_dailylate_runs_compare(cfg):
    cfg.sections.setdefault("compare", {})["v2_root"] = str(Path(cfg.paths["root"]).parent / "case_real_v2")
    Cycle(cfg, "dailylate", NOW.replace(hour=0), factories([])).run()
    out = Path(cfg.paths["root"]) / "compare/2026/12"
    assert (out / "compare_20261210.txt").exists() and (out / "compare_20261205.txt").exists()


def test_eu_cycles_apart(cfg, monkeypatch):
    """Baltic streams run only in the eu cycles (own lock group), never in the main ones.
    Minimal on purpose (eu streams, 30 Dec 2026): which providers each cycle calls, no aggregation."""
    monkeypatch.setattr("feedcase.cycle.aggregate_hours", lambda *a, **k: 0)
    from feedcase.cycle import LOCK_GROUP
    calls = []
    Cycle(cfg, "hourly", NOW, factories(calls)).run()
    assert not {"lt", "lv", "ee"} & {c[0] for c in calls}
    calls.clear()
    Cycle(cfg, "eu_hourly", NOW, factories(calls)).run()
    assert [c[0] for c in calls] == ["lt", "lv", "ee", "dwd", "mf", "ukmo", "sepa"]      # ea: not before minute 30
    ukmo = calls[5]
    assert (ukmo[3] - ukmo[2]) == dt.timedelta(hours=4) and ukmo[3] == calls[0][3]      # H-4..H
    assert LOCK_GROUP["eu_hourly"] == LOCK_GROUP["eu_catchup"] == "eu"
    assert "italiameteo" not in {c[0] for c in calls}
    calls.clear()
    Cycle(cfg, "eu_catchup", NOW, factories(calls)).run()
    assert ("dwd", "hourly_products", "recent") in calls and any(c[:2] == ("dwd", "daily") for c in calls)
    uk = [c for c in calls if c[0] == "ukmo"]
    assert [c[1] for c in uk[:3:2]] == ["late", "api"] and uk[0][2] == NOW - dt.timedelta(hours=72)
    calls.clear()
    c = Cycle(cfg, "eu_catchup", NOW, factories(calls, failing=("ukmo",)))
    assert c.run() == 1 and [r[2] for r in c.results if r[0] == "ukmo"] == ["FAIL", "FAIL"]
    assert all(r[2] == "ok" for r in c.results if r[0] != "ukmo")
    calls.clear()
    Cycle(cfg, "it_hourly", NOW, factories(calls)).run()
    assert [c[0] for c in calls] == ["italiameteo"]
    assert LOCK_GROUP["it_hourly"] == LOCK_GROUP["it_catchup"] == "it"


def test_uk_rain_gauges(cfg, monkeypatch):
    """EA once an hour (run after minute 30, today's hours); catch-up with the archive and the daily totals;
    a run without ea does not count as a run with 0 stations. Minimal: no aggregation."""
    monkeypatch.setattr("feedcase.cycle.aggregate_hours", lambda *a, **k: 0)
    day = dt.datetime(2026, 12, 30)
    calls = []
    for k in range(4):                                       # 12:09, 12:39, 13:09, 13:39; ea is down
        Cycle(cfg, "eu_hourly", day + dt.timedelta(hours=12, minutes=9 + 30 * k),
              factories(calls, failing=("ea",))).run()
    ea = [c for c in calls if c[0] == "ea"]
    assert [c[2:] for c in ea] == [(day + dt.timedelta(hours=1), day + dt.timedelta(hours=h)) for h in (12, 13)]
    root = Path(cfg.paths["root"])
    text = "".join(p.read_text() for p in root.rglob("ALERT_*"))      # (the fakes write TA only: others alert)
    assert " ea RR_1" not in text                            # two failed runs, two runs without ea
    Cycle(cfg, "eu_hourly", day + dt.timedelta(hours=14, minutes=39), factories(calls, failing=("ea",))).run()
    alert = next(root.rglob("ALERT_*")).read_text()
    assert " ea RR_1" in alert
    calls.clear()
    Cycle(cfg, "eu_catchup", day + dt.timedelta(hours=2, minutes=50), factories(calls)).run()
    ea = [c for c in calls if c[0] == "ea"]
    assert ea[0][1] == "hourly" and ea[0][4] == "both" and ea[0][3] - ea[0][2] == dt.timedelta(hours=71)
    assert ea[1] == ("ea", "daily", dt.date(2026, 12, 20), dt.date(2026, 12, 29))    # 09->09 of today not complete
    assert [c[1] for c in calls if c[0] == "sepa"] == ["hourly", "daily"]


def test_france_catchup(cfg, monkeypatch):
    """Live API at most 23 h back; daily archive once a day; hourly archive every 7 days, longer back after a pause,
    again the next day when it failed. Minimal: no aggregation."""
    monkeypatch.setattr("feedcase.cycle.aggregate_hours", lambda *a, **k: 0)
    cfg.sections["cycle"]["mf_archive_every_days"] = 7         # not the operational setting

    def run(when, failing=()):
        calls = []
        Cycle(cfg, "eu_catchup", when, factories(calls, failing=failing)).run()
        return [c[1:] for c in calls if c[0] == "mf"]
    t = dt.datetime(2026, 12, 15, 14, 50)
    H = t.replace(minute=0)
    assert run(t.replace(hour=2)) == [("hourly", H.replace(hour=2) - dt.timedelta(hours=23), H.replace(hour=2))]
    assert [c[:2] for c in run(t, failing=("mf",))][1:] == [("recent", "daily"), ("recent", "hourly")]
    one = run(t)                                               # the failed round did not count
    assert one[1] == ("recent", "daily", dt.date(2026, 12, 5), dt.date(2026, 12, 15))
    assert one[2] == ("recent", "hourly", H - dt.timedelta(days=10), H)
    assert len(run(t + dt.timedelta(days=6))) == 2             # not due
    later = run(t + dt.timedelta(days=20))
    assert later[2][3] - later[2][2] == dt.timedelta(days=23)


def test_requests_of_the_keyed_api_are_counted(cfg):
    """ukmo and mf use a second Http object for the API with a key: its requests belong in the summary."""
    c = Cycle(cfg, "eu_hourly", NOW, factories([]))
    obj = c.provider("mf")
    obj.api_http = type("H", (), {"requests": 4, "retried": 2})()
    c.factories = {"mf": lambda cfg: obj}
    c.step("mf", "x", lambda p: {})
    assert c.results[-1][3:5] == (obj.http.requests + 4, obj.http.retried + 2)


def test_country_cycles(cfg, monkeypatch):
    """One job per European country (eu_<stream>, 1 Jan 2027): only that stream, its catch-up, own lock.
    Minimal: which calls are made, no aggregation."""
    from feedcase.config import ConfigError
    from feedcase.cycle import country_of
    monkeypatch.setattr("feedcase.cycle.aggregate_hours", lambda *a, **k: 0)
    t = dt.datetime(2026, 12, 31, 19, 5)

    def run(name):
        calls = []
        Cycle(cfg, name, t, factories(calls)).run()
        return calls
    dwd = run("eu_dwd")
    assert {c[0] for c in dwd} == {"dwd"}
    assert [c[1] for c in dwd][:1] == ["hourly"] and ("dwd", "hourly_products", "recent") in dwd
    assert any(c[1] == "daily" for c in dwd)
    h = [c for c in dwd if c[1] == "hourly"][0]
    assert h[3] - h[2] == dt.timedelta(hours=47)                 # eu_country_hours = 48
    ee = run("eu_ee")
    assert [c[:2] for c in ee] == [("ee", "hourly")] and ee[0][3] - ee[0][2] == dt.timedelta(hours=2)
    it = run("eu_italiameteo")
    assert it[0][3] - it[0][2] == dt.timedelta(hours=71)
    assert {c[1] for c in run("eu_mf")} >= {"hourly", "recent"}   # archive every night
    assert [c[1] for c in run("eu_sepa")] == ["hourly", "daily"]
    assert country_of(cfg, "eu_hourly") is None and country_of(cfg, "eu_frost") is None
    with pytest.raises(ConfigError):
        Cycle(cfg, "eu_xx", t)


def test_country_gap(cfg, monkeypatch):
    """After a gap a country job reads back to its last good run + 3 h, capped by the source (1 Jan 2027)."""
    monkeypatch.setattr("feedcase.cycle.aggregate_hours", lambda *a, **k: 0)
    t = dt.datetime(2027, 1, 10, 19, 5)

    def run(name, when):
        calls = []
        Cycle(cfg, name, when, factories(calls)).run()
        return calls
    run("eu_lt", t - dt.timedelta(days=5))                      # a good run, then 5 days of maintenance
    h = [c for c in run("eu_lt", t) if c[1] == "hourly"][0]
    assert h[3] - h[2] == dt.timedelta(hours=5 * 24 + 3 - 1)
    h = [c for c in run("eu_lt", t + dt.timedelta(days=1)) if c[1] == "hourly"][0]
    assert h[3] - h[2] == dt.timedelta(hours=47)                 # back to normal
    run("eu_lv", t - dt.timedelta(days=5))
    h = [c for c in run("eu_lv", t) if c[1] == "hourly"][0]
    assert h[3] - h[2] == dt.timedelta(hours=46)                 # Latvia: the operational file (47 hours)
    run("eu_dwd", t - dt.timedelta(days=20))
    d = run("eu_dwd", t)
    r = [c for c in d if c[1] == "hourly_products"]
    assert r and [c for c in d if c[1] == "daily"][0][1:3][1] <= (t - dt.timedelta(days=20)).date()


def test_poland(cfg, monkeypatch):
    """eu_imgw: the saved live values (48 h, after a gap back to the last good run), the saver check, the archives;
    monthly files again for months the monthly cycle no longer does."""
    hours, months = [], []
    monkeypatch.setattr("feedcase.cycle.aggregate_hours", lambda cfg, p, h: hours.append(set(h)))
    monkeypatch.setattr("feedcase.monthly.aggregate_month", lambda cfg, m, p: p == ("imgw",) and months.append(m))
    t = dt.datetime(2027, 1, 10, 22, 5)
    for when, n in ((t - dt.timedelta(days=5), 48), (t, 5 * 24 + 3)):
        calls = []
        assert Cycle(cfg, "eu_imgw", when, factories(calls)).run() == 0
        assert [c[1] for c in calls] == ["hourly", "saver", "archive"]
        assert calls[0][3] - calls[0][2] == dt.timedelta(hours=n - 1)
    assert {dt.datetime(2026, 9, 1, 12)} in hours
    assert months[:2] == [dt.date(2026, 9, 1), dt.date(2026, 10, 1)]


def test_netherlands(cfg, monkeypatch):
    """eu_knmi: 10-minute files (48 h; after a gap at most 96 h), then the files that changed, and their window files."""
    hours = []
    monkeypatch.setattr("feedcase.cycle.aggregate_hours", lambda cfg, p, h: hours.append(set(h)) or 0)
    t = dt.datetime(2027, 1, 20, 22, 35)
    for when, n in ((t - dt.timedelta(days=12), 48), (t, 96)):
        calls = []
        assert Cycle(cfg, "eu_knmi", when, factories(calls)).run() == 0
        assert [c[1] for c in calls] == ["hourly", "changed"] and calls[1][2] == when.date()
        assert calls[0][3] - calls[0][2] == dt.timedelta(hours=n - 1)
    assert {dt.datetime(2026, 12, 15, 12)} in hours


@pytest.mark.parametrize("name", ["hourly", "catchup", "daily", "dailylate"])
def test_frost_runs_last(cfg, name):
    calls = []
    cfg.sections["compare"]["days_back"] = []
    Cycle(cfg, name, NOW, factories(calls)).run()
    order = [c[0] for c in calls]
    assert {"fmi", "dmi", "frost"} <= set(order) and order[-1] == "frost" and order.count("frost") == 1


def test_frost_failure_keeps_what_was_written(cfg):
    """Frost stops half-way: FAIL and rc 1, but the hours written before are counted and aggregated."""
    calls, seen = [], []
    f = factories(calls)

    def frost(c):
        p = Fake(c, "frost", calls)
        p.done = {}

        def hourly(a, b):
            p.done.update(Fake.hourly(p, a, a))
            raise RuntimeError("no time left")
        p.hourly = hourly
        return p
    f["frost"] = frost
    cyc = Cycle(cfg, "hourly", NOW, f)
    agg = cyc._aggregate
    cyc._aggregate = lambda prov, s: (seen.append((prov, len(s))), agg(prov, s))
    assert cyc.run() == 1
    assert ("frost", 1) in seen
    r = next(r for r in cyc.results if r[0] == "frost")
    assert r[2] == "FAIL" and r[5] == 1


def test_frost_time_limit_counts_from_job_start(cfg, monkeypatch):
    import feedcase.cycle as cy
    from feedcase.http import Http
    monkeypatch.setattr(cy, "make_http", lambda c, p: Http.from_config(c))
    cyc = Cycle(cfg, "catchup", NOW)
    cyc.t0 -= 20 * 60                              # 20 minutes waited for the lock
    assert 19 * 60 < cyc.provider("frost").http._left() <= 20 * 60
    assert cyc.provider("smhi").http._left() == float("inf")
