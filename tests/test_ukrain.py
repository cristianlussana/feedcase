"""UK rain gauges (ea, sepa) with replies shaped as in the checks of 29-30 Dec 2026."""

import datetime as dt
import json
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.providers.ukrain import Ea, Sepa, make_ukrain
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
D = dt.datetime(2026, 12, 28)
H, Q = dt.timedelta(hours=1), dt.timedelta(minutes=15)


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config" / "case_v3_storeB.toml")
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


class Dem:
    def elevation(self, lat, lon):
        return 100.0


def values(cfg, name):
    p = next((Path(cfg.paths["root"]) / "eu/uk/raw").rglob(name), None)
    return {r.sourceId: r for r in read_station_file(p)} if p else None


def ea_route(live=None, archive=None, daily=None):
    """live {(measure, stamp): value}; archive {(gauge key, stamp): (value, quality)}."""
    live, archive = live or {}, archive or {}

    def route(url, p):
        if url.endswith("/hydrology/id/stations.json"):
            return FakeResponse(200, json.dumps({"items": [
                {"stationReference": ref, "wiskiID": ref, "lat": 54.341652, "long": -3.218087, "measures": [
                    {"@id": f"http://environment.data.gov.uk/hydrology/id/measures/{key}-rainfall-t-{s}-mm-qualified"}
                    for s in (900, 86400)]} for key, ref in (("guid_589359", "589359"), ("guid2", "E7050"))]}))
        if url.endswith("/flood-monitoring/id/stations"):
            return FakeResponse(200, json.dumps({"items": [
                {"stationReference": "589359", "lat": 54.3, "long": -3.2},
                {"stationReference": "3680", "lat": 52.6, "long": -2.3}, {"stationReference": "nopos"}]}))
        if url.endswith("/flood-monitoring/data/readings"):
            assert "_limit" not in p                              # a limit cuts the reply
            return FakeResponse(200, json.dumps({"items": [
                {"dateTime": f"{t:%Y-%m-%dT%H:%M:%SZ}", "value": v,
                 "measure": f"http://environment.data.gov.uk/flood-monitoring/id/measures/{m}"}
                for (m, t), v in live.items() if f"{t:%Y-%m-%d}" == p["date"]]}))
        assert url.endswith("/hydrology/data/readings.json")
        src = archive if p["period"] == 900 else (daily or {})
        return FakeResponse(200, json.dumps({"items": [
            {"measure": {"@id": f"http://environment.data.gov.uk/hydrology/id/measures/{m}-rainfall-t-{p['period']}-mm-qualified"},
             "date": f"{t:%Y-%m-%d}", "dateTime": f"{t:%Y-%m-%dT%H:%M:%S}", "value": v[0], "quality": v[1],
             **({"completeness": v[2]} if len(v) > 2 else {}),
             **(dict(zip(("valid", "invalid", "missing"), v[3])) if len(v) > 3 else {})}
            for (m, t), v in src.items() if f"{t:%Y-%m-%d}" == p["date"]]}))
    return route


T15 = "-rainfall-tipping_bucket_raingauge-t-15_min-mm"


def test_ea_live(cfg):
    a = D + 24 * H                                                # hour 00 of the 29th: stamps 23:15 .. 00:00
    live = {("589359" + T15, a - k * Q): 0.2 for k in range(4)}
    live |= {("589359" + T15, a + H - k * Q): 1.0 for k in range(4)}
    live |= {("3680" + T15, a + H - k * Q): 2e7 if k == 1 else 0.0 for k in range(4)}        # absurd value
    live |= {("nopos" + T15, a + H - k * Q): 0.0 for k in range(4)}
    live |= {("E7050-rainfall-tipping_bucket_raingauge-i-15_min-mm", a + H - k * Q): 0.0 for k in range(4)}
    live |= {("E7050" + T15, a + H - k * Q): 0.0 for k in range(3)}                          # one of four missing
    http = FakeHttp(ea_route(live))
    out = Ea(cfg, http, Dem()).hourly(a, a + H)
    assert sorted(Path(k).name for k in out) == ["ea_England_RR_1_2026122900.txt", "ea_England_RR_1_2026122901.txt"]
    assert values(cfg, "ea_England_RR_1_2026122900.txt")["EA589359"].value == "0.8"
    one = values(cfg, "ea_England_RR_1_2026122901.txt")
    assert set(one) == {"EA589359"} and one["EA589359"].value == "4"
    r = one["EA589359"]
    assert (r.lon, r.lat, r.z) == ("-3.218087", "54.341652", "100")                          # archive position
    assert not any("hydrology/data" in u for u, _ in http.calls)


def test_ea_both_archive_wins(cfg):
    live = {("589359" + T15, D + 5 * H - k * Q): 1.0 for k in range(4)}
    live |= {("3680" + T15, D + 5 * H - k * Q): 0.3 for k in range(4)}
    arch = {("guid_589359", D + 5 * H - k * Q): (1.0, "Suspect" if k == 2 else "Good") for k in range(4)}
    arch |= {("guid2", D + 5 * H - k * Q): (0.1, "Unchecked") for k in range(4)}
    Ea(cfg, FakeHttp(ea_route(live, arch))).hourly(D + 5 * H, D + 5 * H, "both")
    got = values(cfg, "ea_England_RR_1_2026122805.txt")
    assert {k: v.value for k, v in got.items()} == {"EA3680": "1.2", "EAE7050": "0.4"}
    with pytest.raises(ValueError):
        Ea(cfg, FakeHttp(ea_route())).hourly(D, D, "x")


def test_ea_daily(cfg):
    nine = D + 9 * H
    daily = {("guid_589359", nine): (21.2, "Good", "Complete"), ("guid2", nine): (0.0, "Unchecked", "Incomplete")}
    out = Ea(cfg, FakeHttp(ea_route(daily=daily))).daily(dt.date(2026, 12, 29), dt.date(2026, 12, 29))
    assert [Path(k).name for k in out] == ["ea_England_RR_09to09_20261229.txt"]              # dated 28 -> end day 29
    assert {k: v.value for k, v in values(cfg, "ea_England_RR_09to09_20261229.txt").items()} == {"EA589359": "21.2"}


def test_ea_daily_old(cfg):
    """Before about 2010 the totals have no share of valid values (seen 31 Dec 2026)."""
    def run(q, shares, value=4.0):
        day = {("guid_589359", dt.datetime(1965, 1, 15, 9)): (value, q, "Incomplete", shares)}
        return Ea(cfg, FakeHttp(ea_route(daily=day))).daily(dt.date(1965, 1, 16), dt.date(1965, 1, 16))
    assert not run("Suspect", "000") and not run("Missing", ("0", "0", "100"), None)
    assert not run("Good", ("8421", "0", "1578"))
    assert len(run("Good", "000")) == 1 and len(run("Estimated", "000")) == 1
    assert values(cfg, "ea_England_RR_09to09_19650116.txt")["EA589359"].value == "4"


def sepa_route(seen):
    def route(url, p):
        seen.append(p)
        a, b = (dt.datetime.strptime(p[k], "%Y-%m-%dT%H:%M:%SZ") for k in ("from", "to"))
        step = H if p["ts_path"].endswith("Hour.Total") else 24 * H
        t = [a + k * step for k in range(int((b - a) / step) + 1)]

        def s(no, data, lat="55.85329633"):
            return {"station_no": no, "station_latitude": lat, "station_longitude": "-2.387448356",
                    "data": [[f"{x:%Y-%m-%dT%H:%M:%S}.000Z", v, 254] for x, v in data]}
        return FakeResponse(200, json.dumps([
            s("15018", []), s("15018", [(x, 0.2) for x in t]), s("234150", [(x, 500.0) for x in t]),
            s("115301", [(x, None) for x in t]), s("9", [(x, 1.0) for x in t], lat="")]))
    return route


def test_sepa(cfg):
    seen = []
    p = Sepa(cfg, FakeHttp(sepa_route(seen)), Dem())
    out = p.hourly(D, D + 25 * 24 * H)
    assert len(out) == 25 * 24 + 1 and len(seen) == 3             # 10 days per request, no hour twice or lost
    got = values(cfg, "sepa_Scotland_RR_1_2026122807.txt")
    assert {k: v.value for k, v in got.items()} == {"SEPA15018": "0.2"} and got["SEPA15018"].z == "100"
    assert p.dropped == 25 * 24 + 1
    out = p.daily(dt.date(2026, 12, 28), dt.date(2026, 12, 29))
    assert seen[-1]["from"] == "2026-12-27T09:00:00Z" and seen[-1]["ts_path"] == "1/*/RE/HDay.Total"
    assert sorted(Path(k).name for k in out) == [f"sepa_Scotland_RR_09to09_202612{d}.txt" for d in (28, 29)]


def test_sepa_quality_and_referer(cfg):
    data = [["2026-12-28T00:00:00.000Z", 3.0, 150], ["2026-12-28T01:00:00.000Z", 2.0, 100]]
    http = FakeHttp(lambda u, p: FakeResponse(200, json.dumps([
        {"station_no": "15018", "station_latitude": "55.8", "station_longitude": "-2.3", "data": data}])))
    out = Sepa(cfg, http).hourly(D, D + H)
    assert [Path(k).name for k in out] == ["sepa_Scotland_RR_1_2026122801.txt"]
    assert http.headers == {"Referer": "MET Norway feedcase"}


def test_sepa_error(cfg):
    http = FakeHttp(lambda u, p: FakeResponse(200, '{"type": "error", "code": "TooManyCredits", "message": "limit"}'))
    with pytest.raises(RuntimeError, match="TooManyCredits"):
        Sepa(cfg, http).hourly(D, D)


def test_make(cfg):
    assert make_ukrain("ea", cfg, None).stream == "ea" and make_ukrain("sepa", cfg, None).stream == "sepa"
    assert cfg.nation("ea") == cfg.nation("sepa") == cfg.nation("ukmo") == "uk"
