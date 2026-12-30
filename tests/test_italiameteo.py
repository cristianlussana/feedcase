"""Italy (ItaliaMeteo) with replies shaped as in the step 0 on PPI (29 Dec 2026)."""

import datetime as dt
import json
import os
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.providers.italiameteo import ItaliaMeteo, ItaliaMeteoError, read_credentials, station_id
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
NOW = dt.datetime(2026, 12, 29, 13, 5)


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config" / "case_v3_storeB.toml")
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    c.sections["italiameteo"]["networks"] = ["dpcn-lombardia"]
    c.sections["italiameteo"]["credentials"] = str(tmp_path / "it.cfg")
    return c


def vals(var, trange, pairs, lev="103,2000,0,0"):
    return {"var": var, "lev": lev, "trange": trange,
            "val": [{"val": v, "ref": t, "rel": r} for t, v, r in pairs]}


REPLY = {"descr": {}, "data": [
    {"stat": {"lat": 46.00413, "lon": 8.74272, "net": "dpcn-lombardia",
              "details": [{"var": "B01019", "val": "Luino v. Piero Chiara"}, {"var": "B07030", "val": 205.0}]},
     "prod": [
         vals("B12101", "254,0,0", [("2026-12-28T11:50:00", 281.75, 1), ("2026-12-28T12:00:00", 281.95, 1),
                                    ("2026-12-28T13:00:00", 282.05, 0)]),
         vals("B13011", "1,0,600", [(f"2026-12-28T{h}:00", 0.2, 1) for h in
                                    ("11:10", "11:20", "11:30", "11:40", "11:50", "12:00")]
              + [("2026-12-28T12:10:00", 0.4, 1)], lev="1,0,0,0"),
         # 5-min sums (as some dpcn networks): twelve values 12:05..13:00 -> 13 complete
         vals("B13011", "1,0,300", [(f"2026-12-28T{(12 + (m // 60)):02d}:{m % 60:02d}:00", 0.1, 1)
                                    for m in range(5, 65, 5)], lev="1,0,0,0"),
         vals("B10051", "254,0,0", [("2026-12-28T12:00:00", 101325.0, 1)], lev="101,0,0,0"),
         vals("B11041", "2,0,3600", [("2026-12-28T12:00:00", 7.24, 1)], lev="103,10000,0,0")]},
    {"stat": {"lat": 45.71853, "lon": 9.10037, "net": "dpcn-lombardia", "details": []},
     "prod": [vals("B12101", "254,0,0", [("2026-12-28T12:00:00", 280.15, 1)])]}]}


def rows(out, name):
    path = next(Path(k) for k in out if k.endswith(name))
    return {r.sourceId: r for r in read_station_file(path)}


def test_hourly_live(cfg):
    calls = []

    def route(url, params):
        calls.append(params)
        return FakeResponse(200, json.dumps(REPLY))
    out = ItaliaMeteo(cfg, FakeHttp(route)).hourly(dt.datetime(2026, 12, 28, 12), dt.datetime(2026, 12, 28, 13),
                                                   now=NOW)
    sid = station_id("dpcn-lombardia", 46.00413, 8.74272)
    assert sid == "ITdpcn-lombardia_460041_87427"
    ta = rows(out, "italiameteo_Italy_TA_2026122812.txt")
    assert ta[sid].value == "8.8" and ta[sid].z == "205" and ta[sid].lon == "8.74272"
    assert ta["ITdpcn-lombardia_457185_91004"].z == "NA"       # no B07030, no DEM
    assert not any(k.endswith("TA_2026122813.txt") for k in out)  # rel = 0 dropped
    assert rows(out, "RR_1_2026122812.txt")[sid].value == "1.2"  # six 10-min sums
    assert rows(out, "RR_1_2026122813.txt")[sid].value == "1.2"  # 5-min sums complete; 10-min not
    assert rows(out, "PR_2026122812.txt")[sid].value == "1013.3"
    assert rows(out, "FG_2026122812.txt")[sid].value == "7.2"
    assert "/eu/italy/raw/hour01/2026/12/28/" in next(iter(out))
    q = calls[0]["q"]
    assert calls[0]["networks"] == "dpcn-lombardia"
    assert q == "reftime: >=2026-12-28 11:01,<=2026-12-28 13:00;license:CCBY_COMPLIANT"


class Session:
    def __init__(self, status=200, body='"tok"'):
        self.status, self.body, self.posts = status, body, []

    def post(self, url, json=None, timeout=None):
        self.posts.append((url, json))
        return FakeResponse(self.status, self.body)


def test_archive_login(cfg, tmp_path):
    cred = tmp_path / "it.cfg"
    cred.write_text("username=a@b.it\npassword=secret\n")
    os.chmod(cred, 0o600)
    http = FakeHttp(lambda url, params: FakeResponse(200, json.dumps({"data": []})))
    http.session, http.auth = Session(), None
    p = ItaliaMeteo(cfg, http)
    assert p.hourly(dt.datetime(2025, 6, 15, 0), dt.datetime(2025, 6, 15, 23), now=NOW) == {}
    assert p.logged_in and http.auth.token == "tok"
    assert http.session.posts[0][1] == {"username": "a@b.it", "password": "secret"}
    # live hours: no login
    http2 = FakeHttp(lambda url, params: FakeResponse(200, json.dumps({"data": []})))
    http2.session = Session()
    ItaliaMeteo(cfg, http2).hourly(dt.datetime(2026, 12, 29, 10), dt.datetime(2026, 12, 29, 12), now=NOW)
    assert http2.session.posts == []


def test_credentials_mode(tmp_path):
    cred = tmp_path / "it.cfg"
    cred.write_text("username=a@b.it\npassword=x\n")
    os.chmod(cred, 0o644)
    with pytest.raises(ItaliaMeteoError):
        read_credentials(cred)
    os.chmod(cred, 0o600)
    assert read_credentials(cred) == ("a@b.it", "x")
