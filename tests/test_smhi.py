"""SMHI provider with replies shaped like the real ones (step-0 X05/X07/Y02)."""

import datetime as dt
import gzip
import json
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.providers.smhi import Smhi, daily_label
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
DATA = Path(__file__).parent / "data" / "smhi"
URL = "https://opendata-download-metobs.smhi.se/api/version/1.0"


def ms(t: dt.datetime) -> int:
    return int((t - dt.datetime(1970, 1, 1)).total_seconds()) * 1000


ABISKO = {"key": "188790", "name": "Abisko Aut", "owner": "Polarforskningssekretariatet",
          "from": 1538352000000, "to": 1797067212000, "height": 392.235,
          "latitude": 68.3538, "longitude": 18.8164, "active": True}
STHLM = {"key": "98230", "name": "Stockholm-Observatoriekullen A", "height": 43.133,
         "latitude": 59.3417, "longitude": 18.0549, "active": True}
OLD = {"key": "1", "name": "closed", "height": 1, "latitude": 60, "longitude": 15, "active": False}


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


def J(obj):
    return FakeResponse(200, json.dumps(obj))


def test_daily_label():
    assert daily_label(ms(dt.datetime(2026, 12, 2, 0))) == dt.date(2026, 12, 1)    # param 2
    assert daily_label(ms(dt.datetime(2026, 12, 2, 6))) == dt.date(2026, 12, 2)    # param 5
    assert daily_label(ms(dt.datetime(2026, 12, 1, 18))) == dt.date(2026, 12, 1)   # 19/20


def test_latest_hour(cfg, tmp_path):
    t = dt.datetime(2026, 12, 12, 11)

    def route(url, p):
        param = url.split("/parameter/")[1].split("/")[0]
        if param == "1":
            return J({"station": [
                dict(ABISKO, value=[{"date": ms(t), "value": "-7.3", "quality": "G"}]),
                dict(STHLM, value=[{"date": ms(t), "value": "2.1", "quality": "Y"}]),
                dict(OLD, value=[{"date": ms(t), "value": "9", "quality": "R"}]),
                dict(STHLM, key="2", value=None)]})
        if param == "7":
            return J({"station": [dict(STHLM, value=[{"date": ms(t), "value": "0.0", "quality": "G"}])]})
        return FakeResponse(404, "")

    http = FakeHttp(route)
    s = Smhi(cfg, http).latest_hour()
    assert len(http.calls) == 7
    assert http.calls[0][0] == f"{URL}/parameter/1/station-set/all/period/latest-hour/data.json"
    f = tmp_path / "case_real_v3/raw/hour01/2026/12/12/smhi_Sweden_TA_2026121211.txt"
    assert f.read_text() == ("sourceId;lon;lat;z;value\n"
                             "SMHI188790;18.8164;68.3538;392.235;-7.3\n"
                             "SMHI98230;18.0549;59.3417;43.133;2.1\n")
    assert len(s) == 2


def test_latest_day_per_station_and_daily(cfg, tmp_path):
    t0 = dt.datetime(2026, 12, 11, 12)

    def route(url, p):
        if url == f"{URL}/parameter/1.json":
            return J({"station": [STHLM, OLD]})
        if url == f"{URL}/parameter/5.json":
            return J({"station": [STHLM, ABISKO]})
        if "/parameter/1/station/98230/period/latest-day/" in url:
            # per-station data.json: station.height is the sensor height (2.0), not used
            return J({"station": {"key": "98230", "height": 2.0},
                      "value": [{"date": ms(t0), "value": "1.0", "quality": "G"},
                                {"date": ms(t0 + dt.timedelta(minutes=30)), "value": "5", "quality": "G"},
                                {"date": ms(t0 + dt.timedelta(hours=1)), "value": "1.5", "quality": "G"}]})
        if "/parameter/5/station/98230/period/latest-day/" in url:
            return J({"value": [{"from": ms(dt.datetime(2026, 12, 10, 6)),
                                 "to": ms(dt.datetime(2026, 12, 11, 6)),
                                 "ref": "2026-12-10", "value": "3.4", "quality": "G"}]})
        if "/parameter/5/station/188790/" in url:
            return FakeResponse(404, "")
        if url.endswith(".json") and "/station/" not in url:
            return J({"station": []})
        raise AssertionError(url)

    http = FakeHttp(route)
    smhi = Smhi(cfg, http)
    smhi.hourly_period("latest-day", codes=("TA",))
    base = tmp_path / "case_real_v3/raw/hour01/2026/12/11"
    assert (base / "smhi_Sweden_TA_2026121112.txt").read_text().endswith("SMHI98230;18.0549;59.3417;43.133;1\n")
    assert (base / "smhi_Sweden_TA_2026121113.txt").exists()
    assert len(list(base.iterdir())) == 2                    # the :30 value is not hourly
    smhi.daily("latest-day", codes=("RR",))
    f = tmp_path / "case_real_v3/raw/day/2026/12/11/smhi_Sweden_RR_20261211.txt"
    assert f.read_text().endswith("SMHI98230;18.0549;59.3417;43.133;3.4\n")
    assert not any("/station/1/" in u for u, _ in http.calls)   # inactive station skipped


HOURLY = {"1": "TA", "3": "DD", "4": "FF", "6": "UU", "7": "RR_1", "9": "PR", "21": "FG"}


def test_latest_hour_real(cfg, tmp_path):
    """Real latest-hour replies (values of 2026-12-12 09 UTC, step-0 X05)."""
    def route(url, p):
        code = HOURLY[url.split("/parameter/")[1].split("/")[0]]
        return FakeResponse(200, gzip.open(DATA / f"latest_hour_{code}.json.gz").read())
    Smhi(cfg, FakeHttp(route)).latest_hour()
    base = tmp_path / "case_real_v3/raw/hour01/2026/12/12"
    names = sorted(p.name for p in base.iterdir())
    assert names == sorted(f"smhi_Sweden_{c}_2026121209.txt" for c in HOURLY.values())
    for code in HOURLY.values():
        reply = json.load(gzip.open(DATA / f"latest_hour_{code}.json.gz"))
        expect = {s["key"] for s in reply["station"]
                  for v in (s.get("value") or []) if v.get("quality") in ("G", "Y")}
        lines = (base / f"smhi_Sweden_{code}_2026121209.txt").read_text().splitlines()
        assert lines[0] == "sourceId;lon;lat;z;value"
        assert {l.split(";")[0][4:] for l in lines[1:]} == expect, code
    ta = (base / "smhi_Sweden_TA_2026121209.txt").read_text()
    assert "\nSMHI98230;18.0549;59.3417;43.133;" in ta


def test_daily_real(cfg, tmp_path):
    """Real latest-day replies of Stockholm (step-0 Y02): labels follow the CASE v3
    convention (date of to - 1 s)."""
    params = {2: "TAM", 5: "RR", 19: "TAN", 20: "TAX"}

    def route(url, p):
        for k in params:
            if url == f"{URL}/parameter/{k}.json":
                return J({"station": [STHLM]})
            if f"/parameter/{k}/station/98230/period/latest-day/" in url:
                return FakeResponse(200, (DATA / f"day_{k}_98230.json").read_bytes())
        raise AssertionError(url)

    Smhi(cfg, FakeHttp(route)).daily("latest-day")
    day = tmp_path / "case_real_v3/raw/day/2026/12"
    got = {p.name: p.read_text().splitlines()[1] for p in day.rglob("*.txt")}
    assert got == {
        "smhi_Sweden_TAM_20261211.txt": "SMHI98230;18.0549;59.3417;43.133;-0.8",
        "smhi_Sweden_RR_20261212.txt": "SMHI98230;18.0549;59.3417;43.133;0.3",   # ref 12-11, 06->06
        "smhi_Sweden_TAN_20261211.txt": "SMHI98230;18.0549;59.3417;43.133;-1.8",
        "smhi_Sweden_TAX_20261211.txt": "SMHI98230;18.0549;59.3417;43.133;0.2"}


def test_hourly_latest_day_real(cfg, tmp_path):
    def route(url, p):
        if url == f"{URL}/parameter/1.json":
            return J({"station": [STHLM]})
        return FakeResponse(200, (DATA / "hour_1_98230_latestday.json").read_bytes())
    Smhi(cfg, FakeHttp(route)).hourly_period("latest-day", codes=("TA",))
    files = sorted((tmp_path / "case_real_v3/raw/hour01").rglob("*.txt"))
    assert len(files) == 25
    assert files[0].name == "smhi_Sweden_TA_2026121109.txt"
    assert files[0].read_text().splitlines()[1] == "SMHI98230;18.0549;59.3417;43.133;-0.7"


# corrected-archive CSV as SMHI writes it (header block, then data lines)
CSV_HOURLY = """Stationsnamn;Stationsnummer;Stationsnät;Mäthöjd (meter över marken)
Stockholm-Observatoriekullen A;98230;SMHIs stationsnät;2.0

Parameternamn;Beskrivning;Enhet
Lufttemperatur;momentanvärde, 1 gång/tim;degree celsius

Tidsperiod (fr.o.m);Tidsperiod (t.o.m);Höjd (meter över havet);Latitud (decimalgrader);Longitud (decimalgrader)
1996-10-01 00:00:00;2026-09-01 06:00:00;43.133;59.3417;18.0549

Datum;Tid (UTC);Lufttemperatur;Kvalitet;;Tidsutsnitt:
2025-12-31;23:00:00;1.0;G;;Kvalitetskontrollerade historiska data (utom de senaste 3 mån)
2026-01-01;00:00:00;-2.5;G;;
2026-01-01;00:30:00;-2.6;G;;
2026-01-01;01:00:00;-2.7;Y;;
2026-01-01;02:00:00;-9.9;R;;
2026-01-01;03:00:00;;G;;
2026-08-31;23:00:00;14.2;G;;
"""
CSV_DAILY = """Stationsnamn;Stationsnummer;Stationsnät;Mäthöjd (meter över marken)
Stockholm-Observatoriekullen A;98230;SMHIs stationsnät;2.0

Tidsperiod (fr.o.m);Tidsperiod (t.o.m);Höjd (meter över havet);Latitud (decimalgrader);Longitud (decimalgrader)
1961-01-01 00:00:00;2026-09-01 06:00:00;43.133;59.3417;18.0549

Från Datum Tid (UTC);Till Datum Tid (UTC);Representativt dygn;Nederbördsmängd;Kvalitet;;Tidsutsnitt:
2025-12-31 06:00:01;2026-01-01 06:00:00;2025-12-31;1.2;G;;Kvalitetskontrollerade historiska data
2026-01-01 06:00:01;2026-01-02 06:00:00;2026-01-01;0.4;G;;
2026-01-02 06:00:01;2026-01-03 06:00:00;2026-01-02;5.0;R;;
"""


def test_parse_archive():
    from feedcase.providers.smhi import parse_archive_daily, parse_archive_hourly
    q = {"G", "Y", ""}
    h = parse_archive_hourly(CSV_HOURLY, dt.datetime(2026, 1, 1), dt.datetime(2026, 8, 31, 23), q)
    assert h == [(dt.datetime(2026, 1, 1, 0), -2.5), (dt.datetime(2026, 1, 1, 1), -2.7),
                 (dt.datetime(2026, 8, 31, 23), 14.2)]
    d = parse_archive_daily(CSV_DAILY, dt.date(2026, 1, 1), dt.date(2026, 12, 31), q)
    # precipitation 06 -> 06 labelled with the end day (date of to - 1 s), as the JSON values
    assert d == [(dt.date(2026, 1, 1), 1.2), (dt.date(2026, 1, 2), 0.4)]


def test_corrected_archive_download(cfg):
    closed = dict(OLD, key="5", to=ms(dt.datetime(2026, 3, 1)), active=False)     # closed in 2026: used
    gone = dict(OLD, key="6", to=ms(dt.datetime(2020, 1, 1)), active=False)       # closed before: not asked
    asked = []

    def route(url, p):
        if url.endswith("/parameter/1.json"):
            return J({"station": [STHLM, closed, gone]})
        if url.endswith("/parameter/5.json"):
            return J({"station": [STHLM]})
        asked.append(url)
        if "/station/98230/period/corrected-archive/data.csv" in url:
            return FakeResponse(200, CSV_HOURLY if "/parameter/1/" in url else CSV_DAILY)
        return FakeResponse(404)

    s = Smhi(cfg, FakeHttp(route))
    out = s.hourly_period("corrected-archive", ("TA",), start=dt.datetime(2026, 1, 1),
                          end=dt.datetime(2026, 8, 31, 23))
    assert len(asked) == 2 and not any("/station/6/" in u for u in asked)
    names = sorted(Path(k).name for k in out)
    assert names == ["smhi_Sweden_TA_2026010100.txt", "smhi_Sweden_TA_2026010101.txt",
                     "smhi_Sweden_TA_2026083123.txt"]
    p = next(Path(k) for k in out if k.endswith("2026010100.txt"))
    assert p.read_text() == "sourceId;lon;lat;z;value\nSMHI98230;18.0549;59.3417;43.133;-2.5\n"
    out = s.daily("corrected-archive", ("RR",), first=dt.date(2026, 1, 1), last=dt.date(2026, 8, 31))
    assert sorted(Path(k).name for k in out) == ["smhi_Sweden_RR_20260101.txt", "smhi_Sweden_RR_20260102.txt"]


def test_cli_corrected_archive(cfg, tmp_path, monkeypatch, capsys):
    from feedcase import http as httpmod
    from feedcase.cli import main

    def route(url, p):
        if url.endswith("/parameter/1.json"):
            return J({"station": [STHLM, dict(ABISKO)]})
        if "/station/98230/period/corrected-archive/data.csv" in url:
            return FakeResponse(200, CSV_HOURLY)
        return FakeResponse(404)
    fake = FakeHttp(route)
    monkeypatch.setattr(httpmod.Http, "from_config", classmethod(lambda cls, cfg, auth=None: fake))
    rc = main(["download", "--config", str(CONFIG), "--path", f"root={tmp_path}/case_real_v3",
               "--provider", "smhi", "--what", "hourly", "--period", "corrected-archive",
               "--from", "2026-01-01T00", "--to", "2026-01-31T23", "--elements", "TA",
               "--stations", "98230"])
    assert rc == 0
    assert all("/station/188790/" not in u for u, _ in fake.calls)       # --stations
    out = capsys.readouterr().out
    assert "smhi_Sweden_TA_2026010101.txt" in out and "2026083123" not in out
