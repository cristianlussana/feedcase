"""Germany (DWD open data) with files shaped as in the step 0 on PPI (29-30 Dec 2026)."""

import datetime as dt
import io
import zipfile
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.providers.dwd import Dwd, historical_overlaps, parse_stations
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
DESC = ("Stations_id von_datum bis_datum Stationshoehe geoBreite geoLaenge Stationsname Bundesland Abgabe\n"
        "----------- --------- --------- ------------- --------- --------- ----------------------------------------- ---------- --------\n"
        "03987 18930101 20261229             81     52.3813   13.0622 Potsdam                                  Brandenburg     Frei\n")


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config" / "case_v3_storeB.toml")
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


def zipped(name, text):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, text)
    return b.getvalue()


def ten_min():
    tt = "STATIONS_ID;MESS_DATUM;  QN;PP_10;TT_10;TM5_10;RF_10;TD_10;eor\n" + "".join(
        f"3987;202612301{m // 60}{m % 60:02d};    2; 1001.9;   {4.0 + m / 100:.1f};   3.1;  88.7;   3.3;eor\n"
        for m in range(10, 130, 10))
    rr = "STATIONS_ID;MESS_DATUM;  QN;RWS_DAU_10;RWS_10;RWS_IND_10;eor\n" + "".join(
        f"3987;202612301{m // 60}{m % 60:02d};    2;   0;   0.10;   1;eor\n" for m in range(10, 130, 10))
    return {"air_temperature": ("10minutenwerte_TU_03987_now.zip", "produkt_zehn_now_tu_03987.txt", tt),
            "precipitation": ("10minutenwerte_nieder_03987_now.zip", "produkt_zehn_now_rr_03987.txt", rr)}


def route_for(files):
    def route(url, params):
        for folder, (zname, member, text) in files.items():
            if url.endswith(f"/{folder}/"):
                return FakeResponse(200, f'<a href="{zname}">x</a> <a href="x_Beschreibung_Stationen.txt">d</a>')
            if url.endswith(f"/{folder}/x_Beschreibung_Stationen.txt"):
                return FakeResponse(200, DESC.encode("latin-1"))
            if url.endswith(f"/{folder}/{zname}"):
                return FakeResponse(200, zipped(member, text))
        return FakeResponse(404, b"")
    return route


def rows(out, name):
    return {r.sourceId: r for r in read_station_file(next(Path(k) for k in out if k.endswith(name)))}


def test_stations():
    assert parse_stations(DESC) == {"03987": (13.0622, 52.3813, 81.0)}


def test_live_10min(cfg):
    files = {f"10_minutes/{k}/now": v for k, v in ten_min().items()}
    out = Dwd(cfg, FakeHttp(route_for(files))).hourly(dt.datetime(2026, 12, 30, 11), dt.datetime(2026, 12, 30, 12))
    ta = rows(out, "dwd_Germany_TA_2026123011.txt")["DWD03987"]
    assert ta.value == "4.6" and ta.z == "81" and ta.lon == "13.0622"      # TT_10 at 11:00
    assert rows(out, "RR_1_2026123011.txt")["DWD03987"].value == "0.6"    # six 10-min sums 10:10..11:00
    assert rows(out, "RR_1_2026123012.txt")["DWD03987"].value == "0.6"
    assert "/eu/germany/raw/hour01/2026/12/30/" in next(iter(out))


def test_daily_shift(cfg):
    rs = ("STATIONS_ID;MESS_DATUM;QN_6;  RS; RSF;SH_TAG;NSH_TAG;eor\n"
          "3987;20261228;    3;   2.5;   6;   0;-999;eor\n3987;20261229;    3;  -999;   6;   0;-999;eor\n")
    kl = ("STATIONS_ID;MESS_DATUM;QN_3;  FX;  FM;QN_4; RSK;RSKF; SDK;SHK_TAG;  NM; VPM;  PM; TMK; UPM; TXK; TNK; TGK;eor\n"
          "3987;20261229;   10;  15.7;   7.0;    1;   1.2;   6;    0.333;   0;   6.6;   8.4;  997.05;    5.94;   89.92;    8.5;    3.5;    2.2;eor\n")
    files = {"daily/more_precip/recent": ("tageswerte_RR_03987_akt.zip", "produkt_nieder_tag_03987.txt", rs),
             "daily/kl/recent": ("tageswerte_KL_03987_akt.zip", "produkt_klima_tag_03987.txt", kl)}
    out = Dwd(cfg, FakeHttp(route_for(files))).daily(dt.date(2026, 12, 28), dt.date(2026, 12, 30))
    assert rows(out, "dwd_Germany_RR_20261229.txt")["DWD03987"].value == "2.5"   # RS of 28 -> RR of 29
    assert rows(out, "dwd_Germany_RR_20261230.txt")["DWD03987"].value == "1.2"   # RS missing -> RSK of 29
    assert rows(out, "dwd_Germany_TAM_20261229.txt")["DWD03987"].value == "5.9"  # TMK, no shift
    assert "/eu/germany/raw/day/2026/12/29/" in next(iter(out))


def test_historical_names():
    n = "stundenwerte_TU_03987_18930101_20251231_hist.zip"
    assert historical_overlaps(n, 1950, 1950) and not historical_overlaps(n, 2026, 2026)
    assert historical_overlaps("stundenwerte_TU_03987_akt.zip", 1800, 1800)


def test_hourly_recent_bounds(cfg):
    tu = ("STATIONS_ID;MESS_DATUM;QN_9;TT_TU;RF_TU;eor\n3987;2026122822;    1;   5.1;  90.0;eor\n"
          "3987;2026122823;    1;   5.0;  91.0;eor\n3987;2026122900;    1;   4.9;  92.0;eor\n")
    p0 = "STATIONS_ID;MESS_DATUM;QN_8;   P;  P0;eor\n3987;2026122823;    1; 1013.8; 1001.9;eor\n"
    files = {"hourly/air_temperature/recent": ("stundenwerte_TU_03987_akt.zip", "produkt_tu_stunde_03987.txt", tu),
             "hourly/pressure/recent": ("stundenwerte_P0_03987_akt.zip", "produkt_p0_stunde_03987.txt", p0)}
    out = Dwd(cfg, FakeHttp(route_for(files))).hourly_products(dt.datetime(2026, 12, 28, 23),
                                                               dt.datetime(2026, 12, 28, 23))
    assert sorted(Path(k).name for k in out) == ["dwd_Germany_PR_2026122823.txt", "dwd_Germany_TA_2026122823.txt",
                                                 "dwd_Germany_UU_2026122823.txt"]
    assert rows(out, "PR_2026122823.txt")["DWD03987"].value == "1013.8"      # P = sea level
