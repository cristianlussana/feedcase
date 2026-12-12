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
    assert len(http.calls) == 4                      # ranked + base, instant and PT10M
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


def test_daily_fallbacks_from_hourly_files(cfg):
    """TAX/TAN from TAX_1/TAN_1 (19 -> 18), TAMRR and TAM from hourly TA, when Frost v1
    has no daily value for the station."""
    for k in range(24):
        t = dt.datetime(2026, 11, 30, 7) + dt.timedelta(hours=k)          # 30 Nov 07 .. 1 Dec 06
        for code, v in (("TA", 1.0 + k), ("TAX_1", 2.0 + k), ("TAN_1", -1.0 - k)):
            write_station_file(cfg.folder("hour01", t) / f"frost_Norway_{code}_{t:%Y%m%d%H}.txt",
                               [Row.from_values("METSN1:0", 10, 60, 100, v)])
    for k in range(24):
        t = dt.datetime(2026, 12, 1, 7) + dt.timedelta(hours=k)            # 1 Dec 07 .. 2 Dec 06
        for code, v in (("TA", 5.0), ("TAX_1", 6.0), ("TAN_1", 4.0)):
            write_station_file(cfg.folder("hour01", t) / f"frost_Norway_{code}_{t:%Y%m%d%H}.txt",
                               [Row.from_values("METSN1:0", 10, 60, 100, v)])
    Frost(cfg, FakeHttp(lambda u, p: FakeResponse(404, ""))).daily(D1, D1)
    new = files(cfg, "day")
    v = {c: new[f"frost_Norway_{c}_20261201.txt"]["METSN1:0"].value for c in ("TAX", "TAN", "TAMRR", "TAM")}
    # TAX/TAN: 30 Nov 19 .. 1 Dec 18; TAMRR: 30 Nov 07 .. 1 Dec 06 (mean of 1..24);
    # TAM: 1 Dec 01 .. 2 Dec 00 = (19 + ... + 24 + 18 x 5) / 24 = 9.125
    assert v == {"TAX": "25", "TAN": "-24", "TAMRR": "12.5", "TAM": "9.1"}


def test_cli_frost_needs_credentials(cfg, tmp_path, capsys):
    from feedcase.cli import main
    toml = Path(CONFIG).read_text().replace('credentials = "~/.config/case3/frost_curl.cfg"',
                                            f'credentials = "{tmp_path}/missing.cfg"')
    c = tmp_path / "c.toml"
    c.write_text(toml)
    rc = main(["download", "--config", str(c), "--path", f"root={tmp_path}/v3",
               "--provider", "frost", "--what", "hourly", "--from", "2026-12-01T12"])
    assert rc == 2 and "missing.cfg" in capsys.readouterr().err
