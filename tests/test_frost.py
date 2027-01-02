"""Frost v1 provider with real replies (PPI, 12 Dec 2026; 127 stations kept) for
2026-12-01 12 UTC and 2026-12-01, compared with the CASE v2 files of the same hour/day
(tests/data/frost)."""

import datetime as dt
import gzip
import json
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.providers.frost import (Frost, FrostError, read_credentials, round_case)
from feedcase.stationfile import Row, read_station_file, write_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(__file__).parent / "data" / "frost"
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
H12 = dt.datetime(2026, 12, 1, 12)
D1 = dt.date(2026, 12, 1)


def reply(*names):
    ts = []
    for n in names:
        ts += json.load(gzip.open(DATA / f"{n}.json.gz"))["data"]["tseries"]
    return FakeResponse(200, json.dumps({"data": {"tseries": ts}}))


def route(url, p):
    ep = url.split("/obs/")[1].split("/")[0]
    el, t = p["elementids"], p["time"]
    assert p["levels"] == p["sensors"] == p["qualitycodes"] == "all" and p["incobs"] == "true"
    assert "itemlimit" not in p and p["polygon"].startswith("[{")
    if "air_temperature PT10M" in el:
        assert t == "2026-11-30T18:00:00Z/2026-12-01T18:10:00Z"
        return FakeResponse(404, "")
    if "PT10M" in el:
        assert t == "2026-12-01T11:10:00Z/2026-12-01T12:10:00Z"
        return reply("h_pt10m" if ep == "ranked" else "hb_pt10m")
    if "P1D" in el:
        assert t == "2026-12-01T00:00:00Z/2026-12-02T00:00:00Z"
        return reply(*(["d_ranked", "d_pt12h"] if ep == "ranked" else ["d_tam_base", "hb_rr", "hb_pt12h"]))
    assert t == "2026-12-01T12:00:00Z"
    return reply(*(["h_instant", "h_ext"] if ep == "ranked" else ["hb_instant", "hb_ext"]))


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


def files(cfg, kind, day="2026/12/01"):
    base = Path(cfg.paths["root"]) / "raw" / kind / day
    return {p.name: {r.sourceId: r for r in read_station_file(p)} for p in base.glob("*.txt")}


def casev2(name):
    return {r.sourceId: r for r in read_station_file(DATA / "casev2" / name)}


def compare(new, old):
    """values that differ, CASE v2 stations missing, coordinates that differ (> 1e-6)."""
    vd = {k for k in new.keys() & old.keys() if float(new[k].value) != float(old[k].value)}
    miss = set(old) - set(new)
    cd = {k for k in new.keys() & old.keys()
          if abs(float(new[k].lon) - float(old[k].lon)) > 1e-6
          or abs(float(new[k].lat) - float(old[k].lat)) > 1e-6 or new[k].z != old[k].z}
    return vd, miss, cd


def foreign(ids):
    return {k for k in ids if int(k[5:-2]) >= 100000}


def test_round_case_and_credentials(tmp_path):
    assert round_case(9.649999618530273, 1) == 9.7
    assert round_case(0.20000000298023224, 1) == 0.2
    assert round_case(90.5, 0) == 91 and round_case(-0.05, 1) == -0.1
    p = tmp_path / "frost_curl.cfg"
    p.write_text('# comment\nuser = "abc-123:"\n')
    assert read_credentials(p) == ("abc-123", "")
    p.write_text("nothing")
    with pytest.raises(FrostError):
        read_credentials(p)


def test_hourly_vs_casev2(cfg):
    http = FakeHttp(route)
    Frost(cfg, http).hourly(H12, H12)
    assert len(http.calls) == 6                      # ranked + base, instant and PT10M
    new = files(cfg, "hour01")
    assert set(new) >= {f"frost_Norway_{c}_2026120112.txt" for c in
                        ("TA", "TA_010", "UU", "PR", "FF", "DD", "RR_1", "RR_010", "TAX_1", "TAN_1")}
    # known differences (data changed in Frost after the CASE v2 download)
    known_values = {"TA": {"METSN45770:0"}, "UU": {"METSN45770:0"}, "RR_1": {"METSN55820:0"},
                    "TA_010": {"METSN53480:0", "METSN82290:0"}}
    # CASE v2 Norwegian stations that are not in Frost v1 at all (ranked or base)
    gone = {f"METSN{s}:0" for s in (19825, 21680, 26500, 29350, 33890, 43380, 44190,
                                     49085, 50539, 50570, 80707, 84500)}
    # TA_010: every CASE v2 station missing in CASE v3 has no Frost v1 TA at all
    known_missing = {"UU": {"METSN93900:0"}, "PR": {"METSN93900:0"},
                     "FF": {"METSN59695:0", "METSN93900:0", "METSN94990:0"},
                     "TA_010": set(casev2("frost_Norway_TA_010_2026120112.txt"))
                     - set(new["frost_Norway_TA_2026120112.txt"])}
    for code in ("TA", "TA_010", "UU", "PR", "FF", "DD", "RR_1", "RR_010"):
        name = f"frost_Norway_{code}_2026120112.txt"
        old = casev2(name)
        vd, miss, cd = compare(new[name], old)
        assert vd == known_values.get(code, set()), code
        assert miss - foreign(miss) - gone <= known_missing.get(code, set()), (code, miss - foreign(miss))
        assert not cd, (code, cd)
        assert not foreign(new[name]), code          # Frost v1 has no SE/FI stations
    ta = new["frost_Norway_TA_2026120112.txt"]
    assert ta["METSN18700:0"].line() == "METSN18700:0;10.72;59.9423;94;7.8"
    assert "METSN3370:0" in ta                       # ranked drops it: filled from base


def test_rr1_from_10_minutes(cfg):
    Frost(cfg, FakeHttp(route)).hourly(H12, H12)
    new = files(cfg, "hour01")
    rr1 = new["frost_Norway_RR_1_2026120112.txt"]
    rr010 = new["frost_Norway_RR_010_2026120112.txt"]
    # 10-minute values rounded to 0.1 before summing (gibson): 0.15+0.15+0.24+0.33+0.37+0.45
    assert rr010["METSN39970:0"].value == casev2("frost_Norway_RR_010_2026120112.txt")["METSN39970:0"].value == "1.8"
    assert rr010["METSN2980:0"].value == "0.1"
    # stations without a PT1H value get RR_1 from the 10-minute sum
    assert rr1["METSN41005:0"].value == "2.5" and rr1["METSN57630:0"].value == "0"


def test_daily_vs_casev2(cfg):
    Frost(cfg, FakeHttp(route)).daily(D1, D1)
    new = files(cfg, "day")
    blindern = {c: new[f"frost_Norway_{c}_20261201.txt"]["METSN18700:0"].value
                for c in ("RR", "TAM", "TAN", "TAX")}
    assert blindern == {"RR": "5.7", "TAM": "7.6", "TAN": "4.5", "TAX": "8.3"}
    for code in ("TAN", "TAX"):
        vd, miss, cd = compare(new[f"frost_Norway_{code}_20261201.txt"], casev2(f"frost_Norway_{code}_20261201.txt"))
        assert not vd and not cd, code
    rr = new["frost_Norway_RR_20261201.txt"]
    assert rr["METSN77850:0"].value == "0" and rr["METSN100:0"].value == "0"     # -1 -> 0
    vd, _, _ = compare(rr, casev2("frost_Norway_RR_20261201.txt"))
    assert vd == {"METSN26852:0", "METSN55820:0"}                  # 1.8 vs 23.2, 8.9 vs 7.9


def series(stationid, element, points, typeid=510, res="PT10M"):
    return {"header": {"id": {"stationid": stationid, "sensor": 0, "level": 200, "typeid": typeid},
                       "extra": {"element": {"id": element}, "timeseries": {"timeresolution": res},
                                 "station": {"location": [{"from": "2000-01-01T00:00:00Z",
                                                           "to": "9999-01-01T00:00:00Z",
                                                           "value": {"longitude": "10.5", "latitude": "60.25",
                                                                     "elevation(masl/hs)": "321"}}]}}},
            "observations": [{"time": t, "body": {"value": v, "qualitycode": 0}} for t, v in points]}


def test_daily_tax_tan_from_10_minute_extremes(cfg):
    """Stations without 12-hour values (road weather stations): TAX/TAN = max/min of the
    10-minute extremes over D-1 18:00 < t <= D 18:00, at least 130 of 144 values."""
    t0 = dt.datetime(2026, 11, 30, 18)
    steps = [t0 + dt.timedelta(minutes=10 * k) for k in range(146)]      # 18:00 .. 18:10 next day
    stamp = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
    # station 1: full day; the 18:00 value of 30 Nov (outside) is the largest/smallest
    mx1 = [(stamp(t), 30.0 if k == 0 else 5.0 + (k == 144) * 2.04) for k, t in enumerate(steps)]
    mn1 = [(stamp(t), -30.0 if k == 0 else -1.0 - (k == 100) * 3.25) for k, t in enumerate(steps)]
    # station 2: only 100 values -> nothing
    mx2 = [(stamp(t), 1.0) for t in steps[1:101]]
    ts = [series(1, "max(air_temperature PT10M)", mx1), series(1, "min(air_temperature PT10M)", mn1),
          series(2, "max(air_temperature PT10M)", mx2)]

    def route10(url, p):
        if "air_temperature PT10M" in p["elementids"] and "/obs/base/" in url:
            assert p["time"] == "2026-11-30T18:00:00Z/2026-12-01T18:10:00Z"
            return FakeResponse(200, json.dumps({"data": {"tseries": ts}}))
        return FakeResponse(404, "")

    Frost(cfg, FakeHttp(route10)).daily(D1, D1)
    new = files(cfg, "day")
    assert new["frost_Norway_TAX_20261201.txt"]["METSN1:0"].line() == "METSN1:0;10.5;60.25;321;7"
    assert new["frost_Norway_TAN_20261201.txt"]["METSN1:0"].value == "-4.3"
    assert "METSN2:0" not in new["frost_Norway_TAX_20261201.txt"]


def test_daily_tamrr_from_hourly_files_and_no_other_fallback(cfg):
    """TAMRR = mean of hourly TA D-1 07..D 06; TAM/TAX/TAN are never computed from
    hourly files (CASE v2's are not hourly aggregates)."""
    for k in range(48):
        t = dt.datetime(2026, 11, 30, 7) + dt.timedelta(hours=k)
        for code, v in (("TA", 1.0 + k), ("TAX_1", 2.0 + k), ("TAN_1", -1.0 - k)):
            write_station_file(cfg.folder("hour01", t) / f"frost_Norway_{code}_{t:%Y%m%d%H}.txt",
                               [Row.from_values("METSN1:0", 10, 60, 100, v)])
    Frost(cfg, FakeHttp(lambda u, p: FakeResponse(404, ""))).daily(D1, D1)
    new = files(cfg, "day")
    assert set(new) == {"frost_Norway_TAMRR_20261201.txt"}
    assert new["frost_Norway_TAMRR_20261201.txt"]["METSN1:0"].value == "12.5"       # mean of 1..24


def test_hourly_chunked_equals_instant(cfg, tmp_path):
    """Catch-up asks one interval per chunk; the files of hour 12 are the same."""
    Frost(cfg, FakeHttp(route)).hourly(H12, H12)
    one = files(cfg, "hour01")
    c2 = load_config(CONFIG)
    c2.override_paths([f"root={tmp_path}/chunked"])
    calls = []

    def route_chunk(url, p):
        calls.append(p["time"])
        q = dict(p)
        if "PT10M" in p["elementids"]:
            assert p["time"] == "2026-12-01T05:10:00Z/2026-12-01T13:10:00Z"
            q["time"] = "2026-12-01T11:10:00Z/2026-12-01T12:10:00Z"
        else:
            assert p["time"] == "2026-12-01T06:00:00Z/2026-12-01T13:01:00Z"
            q["time"] = "2026-12-01T12:00:00Z"
        return route(url, q)

    Frost(c2, FakeHttp(route_chunk)).hourly(dt.datetime(2026, 12, 1, 6), dt.datetime(2026, 12, 1, 13))
    assert len(calls) == 6                         # 8 hours > instant_max_hours: one chunk, 5 elements per request
    two = files(c2, "hour01")
    assert {k: {s: r.line() for s, r in v.items()} for k, v in two.items()} == \
           {k: {s: r.line() for s, r in v.items()} for k, v in one.items()}


def test_cli_frost_needs_credentials(cfg, tmp_path, capsys):
    from feedcase.cli import main
    toml = Path(CONFIG).read_text().replace('credentials = "~/.config/case3/frost_curl.cfg"',
                                            f'credentials = "{tmp_path}/missing.cfg"')
    c = tmp_path / "c.toml"
    c.write_text(toml)
    rc = main(["download", "--config", str(c), "--path", f"root={tmp_path}/v3",
               "--provider", "frost", "--what", "hourly", "--from", "2026-12-01T12"])
    assert rc == 2 and "missing.cfg" in capsys.readouterr().err


def test_series_choice_hourly_base_daily_ranked(cfg):
    """Hourly: base by typeid order before ranked (SN85890 PR: ranked = typeid 342 = 1017.2,
    CASE v2 = typeid 501 = 1017.4). Daily: ranked first (SN26580 RR: ranked 2.2 = CASE v2,
    base typeid -504 = 1.9 before -4 = 2.2)."""
    from feedcase.providers.frost import Obs
    loc = (14.66, 68.24, 9.0)
    t = "2026-12-12T12:00:00Z"
    hourly = [Obs(85890, "air_pressure_at_sea_level", None, None, None, t, 1017.2, loc, True),
              Obs(85890, "air_pressure_at_sea_level", None, 342, "PT1H", t, 1017.2, loc, False),
              Obs(85890, "air_pressure_at_sea_level", None, 501, "PT1H", t, 1017.4, loc, False),
              Obs(85890, "air_pressure_at_sea_level", None, 506, "PT10M", t, 1017.4, loc, False)]
    f = Frost(cfg, FakeHttp(lambda u, p: FakeResponse(404, "")))
    assert [o.value for o in f.best(hourly).values()] == [1017.4]
    t6 = "2026-12-01T06:00:00Z"
    daily = [Obs(26580, "sum(precipitation_amount P1D)", 200, None, None, t6, 2.2, loc, True),
             Obs(26580, "sum(precipitation_amount P1D)", 200, -504, "P1D", t6, 1.9, loc, False),
             Obs(26580, "sum(precipitation_amount P1D)", 200, -4, "P1D", t6, 2.2, loc, False)]
    assert [o.value for o in f.best(daily, prefer=f.prefer_daily).values()] == [2.2]
    assert [o.value for o in f.best(daily, prefer="base").values()] == [1.9]
    # standard level always before no level
    lv = [Obs(1, "air_temperature", None, 501, "PT1H", t, 9.0, loc, False),
          Obs(1, "air_temperature", 200, 999, "PT1H", t, 5.0, loc, False)]
    assert [o.value for o in f.best(lv).values()] == [5.0]


def test_series_choice_precipitation_ranked(cfg):
    """[frost] prefer_hourly_elements: RR_1 ranked first (SN26975 14 Dec 2026: ranked = typeid
    -4 = 0.7 = CASE v2, base typeid -504 = 0 before -4); other elements stay base first."""
    from feedcase.providers.frost import FrostError, Obs
    loc = (10.0, 60.0, 100.0)
    t = "2026-12-14T16:00:00Z"
    rr = "sum(precipitation_amount PT1H)"
    obs = [Obs(26975, rr, 200, None, None, t, 0.7, loc, True),
           Obs(26975, rr, 200, -504, "PT1H", t, 0.0, loc, False),
           Obs(26975, rr, 200, -4, "PT1H", t, 0.7, loc, False),
           Obs(85890, "air_pressure_at_sea_level", None, None, None, t, 1017.2, loc, True),
           Obs(85890, "air_pressure_at_sea_level", None, 501, "PT1H", t, 1017.4, loc, False)]
    f = Frost(cfg, FakeHttp(lambda u, p: FakeResponse(404, "")))
    got = {k[0]: o.value for k, o in f.best(obs, t).items()}
    assert got == {rr: 0.7, "air_pressure_at_sea_level": 1017.4}
    cfg.sections["frost"]["prefer_hourly_elements"] = {}
    got = {k[0]: o.value for k, o in Frost(cfg, None).best(obs, t).items()}
    assert got[rr] == 0.0
    cfg.sections["frost"]["prefer_hourly_elements"] = {"TA_010": "ranked"}
    with pytest.raises(FrostError, match="TA_010 follows TA"):
        Frost(cfg, None)


def test_fetch_splits_on_503(cfg):
    """Frost 503 for the big request (1 Jan 2027): split the elements in halves; a single element
    that still fails is skipped, the others are read."""
    import json
    from feedcase.http import HttpError
    from feedcase.providers.frost import EXTREMES, INSTANT, Frost
    els = INSTANT + EXTREMES
    bad = els[3].elementid
    seen = []

    def route(url, params):
        ids = params["elementids"].split(",")
        seen.append(len(ids))
        if len(ids) > 3 or bad in ids:
            raise HttpError("503 upstream connect error")
        return FakeResponse(200, json.dumps({"data": {"tseries": []}}))
    f = Frost(cfg, FakeHttp(route))
    f.max_elements = 0                            # all elements in the first request
    f.endpoints = ["ranked"]
    assert f.fetch("2027-01-01T00:00:00Z/2027-01-01T01:00:00Z", els) == []
    assert f.failed_elements == {bad}
    assert seen[0] == len(els) and max(seen[1:]) < len(els)
    assert sum(1 for n in seen if n == 1) >= 1


def test_fetch_max_elements(cfg):
    """max_elements_per_request chunks the element list; a failure halves it for the rest of the run."""
    import json
    from feedcase.http import HttpError
    from feedcase.providers.frost import EXTREMES, INSTANT, Frost
    els = INSTANT + EXTREMES
    seen = []

    def route(url, params):
        n = len(params["elementids"].split(","))
        seen.append(n)
        if n > 4:
            raise HttpError("503")
        return FakeResponse(200, json.dumps({"data": {"tseries": []}}))
    f = Frost(cfg, FakeHttp(route))
    f.endpoints = ["ranked"]
    f.fetch("2027-01-01T00:00:00Z/2027-01-01T01:00:00Z", els)
    assert f.max_elements <= 4 and f.failed_elements == set()
    seen.clear()
    f.fetch("2027-01-01T01:00:00Z/2027-01-01T02:00:00Z", els)
    assert max(seen) <= 4                        # no failed request in the next fetch


# ------------------------------------------------------------- today as single times (patch 0060)
def _frost_at(cfg, now, route_):
    f = Frost(cfg, FakeHttp(route_))
    f.clock = lambda: now
    return f


def _whole_day(url, p):
    """A single time, answered from the saved replies of the whole day."""
    assert "/" not in p["time"]
    r = route(url, dict(p, time="2026-12-01T00:00:00Z/2026-12-02T00:00:00Z",
                        elementids="sum(precipitation_amount P1D)")).json()
    for s in r["data"]["tseries"]:
        s["observations"] = [o for o in s["observations"] if o["time"] == p["time"]]
    return FakeResponse(200, json.dumps(r))


@pytest.mark.parametrize("hour, times", [
    (5, set()), (12, {"2026-12-01T06:00:00Z"}), (19, {"2026-12-01T06:00:00Z", "2026-12-01T18:00:00Z"})])
def test_daily_today_single_times(cfg, hour, times):
    """Today: no interval is asked, only the stamps that exist; a past day as before."""
    day = dt.date(2026, 12, 1)
    f = _frost_at(cfg, dt.datetime(2026, 12, 1, hour, 25), _whole_day)
    f.daily(day, day)
    assert {p["time"] for _, p in f.http.calls} == times
    got = files(cfg, "day")
    assert ("frost_Norway_RR_20261201.txt" in got) == (hour >= 6)
    assert ("frost_Norway_TAX_20261201.txt" in got) == (hour >= 18)
    assert "frost_Norway_TAM_20261201.txt" not in got


def test_daily_today_same_values(cfg, tmp_path):
    """RR, TAX and TAN asked as single times are those of the whole-day request (12-hour stations)."""
    day = dt.date(2026, 12, 1)
    _frost_at(cfg, dt.datetime(2026, 12, 1, 19, 25), _whole_day).daily(day, day)
    one = files(cfg, "day")
    c2 = load_config(CONFIG)
    c2.override_paths([f"root={tmp_path}/whole"])
    _frost_at(c2, dt.datetime(2026, 12, 2, 7), route).daily(day, day)
    two = files(c2, "day")
    for c in ("RR", "TAX", "TAN"):
        name = f"frost_Norway_{c}_20261201.txt"
        assert one[name]
        assert all(two[name][s].line() == r.line() for s, r in one[name].items())


def test_catchup_stops_at_midnight(cfg, monkeypatch):
    """Intervals only before today; of today the hours without files, at most today_max_hours."""
    now = dt.datetime(2026, 12, 2, 12, 40)
    f = _frost_at(cfg, now, lambda u, p: FakeResponse(200, '{"data": {"tseries": []}}'))
    done = {dt.datetime(2026, 12, 2, h) for h in (0, 1, 3, 10, 11, 12)}
    monkeypatch.setattr(f, "_lacks_file", lambda h: h not in done)
    f.hourly(dt.datetime(2026, 11, 29, 13), dt.datetime(2026, 12, 2, 12))
    times = [p["time"] for _, p in f.http.calls]
    inst = {t for t in times if "/" not in t}
    assert inst == {f"2026-12-02T{h:02d}:00:00Z" for h in (2, 4, 5, 6)}
    long = {t for t in times if "/" in t and t[:10] < "2026-12-02"}
    assert long and max(t.split("/")[1] for t in long) == "2026-12-01T23:10:00Z"
    assert "2026-12-01T13:00:00Z/2026-12-01T23:01:00Z" in long


def test_lacks_file(cfg):
    from feedcase.names import hourly_path
    from feedcase.providers.frost import HOUR_FILES
    f = Frost(cfg, FakeHttp(route))
    for c in HOUR_FILES:
        assert f._lacks_file(H12)
        p = hourly_path(cfg, "frost", c, H12)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    assert not f._lacks_file(H12)


def test_today_single_off(cfg):
    """The switch: false asks the whole day as before."""
    f = _frost_at(cfg, dt.datetime(2026, 12, 1, 12), route)
    f.today_single = False
    f.daily(dt.date(2026, 12, 1), dt.date(2026, 12, 1))
    assert "2026-12-01T00:00:00Z/2026-12-02T00:00:00Z" in {p["time"] for _, p in f.http.calls}


def test_deadline_is_not_split(cfg):
    """No time left: the run stops at once (no split, no skipped element)."""
    from feedcase.http import DeadlineError

    def late(url, p):
        raise DeadlineError("no time left")
    f = Frost(cfg, FakeHttp(late))
    with pytest.raises(DeadlineError):
        f.hourly(H12, H12)
    assert f.http.requests == 1 and not f.failed_elements
