"""DMI metObs stream (dmi_Denmark): real replies of the step 0 on PPI, 18 Dec 2026."""

import datetime as dt
import json
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.providers.dmi import Dmi, DmiError
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
DATA = Path(__file__).parent / "data" / "dmi"
H12 = dt.datetime(2026, 12, 16, 12)


def load(name):
    return json.loads((DATA / name).read_text())


def route_for(extra=None):
    """Answers like DMI: station list, and observations of the parameter asked (from the
    step-0 replies), filtered by the datetime asked."""
    files = {"temp_dry": "D02_temp_dry_hour.json", "humidity": "D02_humidity_exact.json",
             "precip_past1h": "D02_precip_past1h_exact.json",
             "temp_max_past12h": "D04_temp_max_past12h.json", "temp_min_past12h": "D04_temp_min_past12h.json"}
    files.update(extra or {})

    def route(url, params):
        if url.endswith("/collections/station/items"):
            return FakeResponse(200, json.dumps(load("D01_stations.json")))
        assert url.endswith("/collections/observation/items") and params["bbox"] == "3,54,35,72"
        f = files.get(params["parameterId"])
        d = load(f) if isinstance(f, str) else json.loads(json.dumps(f or {"features": []}))
        a, _, b = params["datetime"].partition("/")
        b = b or a
        d["features"] = [x for x in d["features"] if a <= x["properties"]["observed"][:19] + "Z" <= b]
        return FakeResponse(200, json.dumps(d))
    return route


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


def test_hourly_files(cfg):
    http = FakeHttp(route_for())
    d = Dmi(cfg, http)
    out = d.hourly(H12, H12, ("TA", "UU", "RR_1"))
    names = sorted(Path(k).name for k in out)
    assert names == ["dmi_Denmark_RR_1_2026121612.txt", "dmi_Denmark_TA_2026121612.txt",
                     "dmi_Denmark_UU_2026121612.txt"]
    ta = {r.sourceId: r for r in read_station_file(next(Path(k) for k in out if "_TA_" in k))}
    assert len(ta) == 65                                               # step 0: 65 stations at 12 UTC
    r = ta["DMI06072"]
    assert (r.lon, r.lat, r.value) == ("10.1272", "56.3027", "9.8")
    assert r.z not in ("", "NA")                                       # height from the station list
    uu = [r.value for r in read_station_file(next(Path(k) for k in out if "_UU_" in k))]
    assert "102" in uu and "1" in uu                                   # 101.76 and 0.6: as DMI delivers, rounded
    # one request per element + one station list
    assert len(http.calls) == 4


def test_only_minute_00_and_window(cfg):
    d = Dmi(cfg, FakeHttp(route_for()))
    out = d.hourly(H12 - dt.timedelta(minutes=50), H12, ("TA",))      # 11:10..12:00: only 12:00 is HH:00
    assert [Path(k).name for k in out] == ["dmi_Denmark_TA_2026121612.txt"]


def test_trace_and_rounding(cfg):
    t = "2026-12-16T12:00:00Z"
    feats = [{"geometry": {"coordinates": [10.0, 56.0]},
              "properties": {"stationId": s, "observed": t, "created": t, "value": v, "parameterId": "precip_past1h"}}
             for s, v in (("06001", -0.1), ("06002", 0.12), ("06003", 0.05), ("06004", 0.54))]
    d = Dmi(cfg, FakeHttp(route_for({"precip_past1h": {"features": feats}})))
    out = d.hourly(H12, H12, ("RR_1",))
    vals = {r.sourceId: r.value for r in read_station_file(Path(next(iter(out))))}
    assert vals == {"DMI06001": "0", "DMI06002": "0.1", "DMI06003": "0.1", "DMI06004": "0.5"}


def test_daily_tan_tax_from_12h(cfg):
    d = Dmi(cfg, FakeHttp(route_for()))
    out = d.daily(dt.date(2026, 12, 16), dt.date(2026, 12, 16))
    tax = {r.sourceId: r.value for r in read_station_file(next(Path(k) for k in out if "_TAX_" in k))}
    assert len(tax) == 59                                              # step 0: 59 stations with 06 and 18
    assert tax["DMI05135"] == "10.3"                                   # max(06: 10.0, 18: 10.3)
    assert Path(next(k for k in out if "_TAX_" in k)).name == "dmi_Denmark_TAX_20261216.txt"


def test_limit_reached_asks_in_halves(cfg):
    def feats(hour, n):
        t = f"2026-12-16T{hour:02d}:00:00Z"
        return [{"geometry": {"coordinates": [10.0, 56.0]},
                 "properties": {"stationId": f"{hour:02d}{k:03d}", "observed": t, "created": t, "value": 1.0}}
                for k in range(n)]
    cfg.sections["dmi"]["limit"] = 150
    http = FakeHttp(route_for({"temp_dry": {"features": feats(11, 100) + feats(13, 100)}}))
    out = Dmi(cfg, http).hourly(dt.datetime(2026, 12, 16, 11), dt.datetime(2026, 12, 16, 13), ("TA",))
    assert sorted(Path(k).name for k in out) == ["dmi_Denmark_TA_2026121611.txt", "dmi_Denmark_TA_2026121613.txt"]
    whens = [p["datetime"] for u, p in http.calls if "observation" in u]
    assert whens == ["2026-12-16T11:00:00Z/2026-12-16T13:00:00Z", "2026-12-16T11:00:00Z/2026-12-16T11:59:59Z",
                     "2026-12-16T12:00:00Z/2026-12-16T13:00:00Z"]
    # one hour still above the limit: an error, not a silent cut
    http = FakeHttp(route_for({"temp_dry": {"features": feats(11, 200)}}))
    with pytest.raises(DmiError, match="limit"):
        Dmi(cfg, http).hourly(dt.datetime(2026, 12, 16, 11), dt.datetime(2026, 12, 16, 11), ("TA",))


def test_cycle_runs_dmi(cfg):
    from feedcase.cycle import Cycle
    calls = []

    class Fake:
        http = None

        def hourly(self, a, b):
            calls.append(("hourly", a, b))
            return {}

        def daily(self, a, b):
            calls.append(("daily", a, b))
            return {}
    stub = {n: (lambda c: Fake()) for n in ("frost", "fmi", "smhi", "dmi", "lt", "lv", "ee", "italiameteo", "dwd")}
    now = dt.datetime(2026, 12, 18, 7, 25)
    Cycle(cfg, "hourly", now, stub).run()
    assert ("hourly", dt.datetime(2026, 12, 18, 5), dt.datetime(2026, 12, 18, 7)) in calls
    calls.clear()
    Cycle(cfg, "daily", now, stub).run()
    assert ("daily", dt.date(2026, 12, 16), dt.date(2026, 12, 18)) in calls
