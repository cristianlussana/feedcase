"""Baltic streams lt/lv/ee with replies shaped as in the step 0 on PPI (29 Dec 2026)."""

import datetime as dt
import json
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.providers.baltic import Estonia, Latvia, Lithuania, ascii_id
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config" / "case_v3_storeB.toml")
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


def rows(path):
    return {r.sourceId: r for r in read_station_file(path)}


def test_lithuania(cfg):
    stations = [{"code": "vilniaus-ams", "name": "Vilniaus AMS",
                 "coordinates": {"latitude": 54.625992, "longitude": 25.107064}}]
    obs = {"station": stations[0], "observations": [
        {"observationTimeUtc": f"2026-12-28 {h:02d}:00:00", "airTemperature": 1.55, "relativeHumidity": 99,
         "precipitation": 0.2 if h == 12 else 0, "seaLevelPressure": None, "windSpeed": 2.3,
         "windGust": 4.6, "windDirection": 175} for h in range(24)]}

    def route(url, params):
        if url.endswith("/stations"):
            return FakeResponse(200, json.dumps(stations))
        if url.endswith("/2026-12-28"):
            return FakeResponse(200, json.dumps(obs))
        return FakeResponse(404, "{}")
    out = Lithuania(cfg, FakeHttp(route)).hourly(dt.datetime(2026, 12, 28, 11), dt.datetime(2026, 12, 28, 12))
    names = sorted(Path(k).name for k in out)
    assert "lt_Lithuania_TA_2026122812.txt" in names and "lt_Lithuania_PR_2026122812.txt" not in names
    ta = rows(next(Path(k) for k in out if k.endswith("TA_2026122812.txt")))
    r = ta["LTvilniaus-ams"]
    assert r.value == "1.6" and r.lon == "25.107064" and r.z == "NA"
    rr = rows(next(Path(k) for k in out if k.endswith("RR_1_2026122812.txt")))
    assert rr["LTvilniaus-ams"].value == "0.2"
    assert len(names) == 2 * 6                 # 2 hours x 6 elements with values
    # a day with 404 (before the archive start) gives nothing
    assert Lithuania(cfg, FakeHttp(route)).hourly(dt.datetime(2016, 6, 15, 0), dt.datetime(2016, 6, 15, 23)) == {}


LV_ST = ('"STATION_ID","NAME","WMO_ID","BEGIN_DATE","END_DATE","LATITUDE","LONGITUDE","GAUSS1","GAUSS2",'
         '"GEOGR1","GEOGR2","ELEVATION","ELEVATION_PRESSURE"\n'
         '"RIGASLU","Riga","26422","1945.01.01 00:00:00","3999.12.31 23:59:00","565800","0240300","1","2",'
         '"24.0597","56.9644","3.5"," "\n')
LV_OP = ('"STATION_ID","ABBREVIATION","DATETIME","VALUE"\n'
         '"RIGASLU","TDRY","2026.12.27 12:00:00","3.2"\n'
         '"RIGASLU","HTDRY","2026.12.27 12:00:00","3.0"\n'
         '"RIGASLU","HPRAB","2026.12.27 12:00:00","-.1"\n'
         '"RIGASLU","HATMX","2026.12.27 12:00:00","3.46"\n'
         '"RIGASLU","VSBA","2026.12.27 12:00:00","20000"\n'
         '"XXXX","TDRY","2026.12.27 12:00:00","1"\n'
         '"RIGASLU","TDRY","2026.12.27 13:00:00","2.8"\n')


def test_latvia(cfg):
    seen = []

    def route(url, params):
        seen.append(url.rsplit("/", 1)[-1])
        if url.endswith("meteo_stacijas.csv"):
            return FakeResponse(200, "\ufeff" + LV_ST)
        if url.endswith("meteo_operativie_dati.csv"):
            return FakeResponse(200, LV_OP)
        return FakeResponse(200, '"STATION_ID","ABBREVIATION","DATETIME","VALUE"\n')
    now = dt.datetime(2026, 12, 27, 14, 30)
    out = Latvia(cfg, FakeHttp(route)).hourly(dt.datetime(2026, 12, 27, 12), dt.datetime(2026, 12, 27, 12), now=now)
    names = sorted(Path(k).name for k in out)
    assert names == ["lv_Latvia_RR_1_2026122712.txt", "lv_Latvia_TAX_1_2026122712.txt", "lv_Latvia_TA_2026122712.txt"]
    ta = rows(next(Path(k) for k in out if "_TA_" in k))
    assert list(ta) == ["LVRIGASLU"] and ta["LVRIGASLU"].value == "3.2" and ta["LVRIGASLU"].z == "3.5"
    assert rows(next(Path(k) for k in out if "_RR_1_" in k))["LVRIGASLU"].value == "0"     # trace -> 0
    assert rows(next(Path(k) for k in out if "_TAX_1_" in k))["LVRIGASLU"].value == "3.5"
    # older than 47 h -> the archive files
    seen.clear()
    Latvia(cfg, FakeHttp(route)).hourly(dt.datetime(2026, 6, 1, 0), dt.datetime(2026, 6, 1, 23), now=now)
    assert "meteo_arhiva_dati_fakt.csv" in seen and "meteo_arhiva_dati_max.csv" in seen


EE = ('<?xml version="1.0" encoding="UTF-8"?><observations timestamp="1798540947">'
      '<station><name>Tallinn-Harku</name><wmocode>26038</wmocode><longitude>24.602891666624284</longitude>'
      '<latitude>59.398122222355134</latitude><precipitations>0.1</precipitations><airpressure>989.8</airpressure>'
      '<relativehumidity>91.4</relativehumidity><airtemperature>4.1</airtemperature><winddirection>229</winddirection>'
      '<windspeed>3.5</windspeed><windspeedmax>4.6</windspeedmax></station>'
      '<station><name>Väike-Maarja</name><wmocode></wmocode><longitude>26.25</longitude><latitude>59.14</latitude>'
      '<airtemperature>3.0</airtemperature><precipitations></precipitations></station>'
      '<station><name>Pärnu jõgi</name><wmocode></wmocode><longitude>24.5</longitude><latitude>58.4</latitude>'
      '<waterlevel>12</waterlevel></station></observations>')


def test_estonia(cfg):
    http = FakeHttp(lambda url, params: FakeResponse(200, EE))
    t = dt.datetime(2026, 12, 29, 10)                     # timestamp = 2026-12-29 10:42:27 UTC
    out = Estonia(cfg, http).hourly(t - dt.timedelta(hours=2), t)
    names = sorted(Path(k).name for k in out)
    assert "ee_Estonia_PR_2026122910.txt" not in names
    ta = rows(next(Path(k) for k in out if "_TA_" in k))
    assert set(ta) == {"EE26038", "EEVaike_Maarja"} and ta["EE26038"].value == "4.1"
    assert rows(next(Path(k) for k in out if "_UU_" in k))["EE26038"].value == "91"
    assert Estonia(cfg, http).hourly(t - dt.timedelta(hours=5), t - dt.timedelta(hours=3)) == {}
    assert ascii_id("Pärnu jõgi") == "Parnu_jogi"


def test_eu_layout_and_move(cfg):
    """European streams write under eu/<nation>/raw; eu-move moves old files (merging)."""
    from feedcase.eumove import eu_move
    from feedcase.names import daily_path, hourly_path
    from feedcase.stationfile import Row, write_station_file
    root = Path(cfg.paths["root"])
    t = dt.datetime(2026, 12, 28, 12)
    assert hourly_path(cfg, "lt", "TA", t) == root / "eu/lithuania/raw/hour01/2026/12/28/lt_Lithuania_TA_2026122812.txt"
    assert hourly_path(cfg, "frost", "TA", t) == root / "raw/hour01/2026/12/28/frost_Norway_TA_2026122812.txt"
    assert daily_path(cfg, "ee", "RR", t.date(), "06to06").parts[-8:-5] == ("eu", "estonia", "raw")
    old = root / "raw/hour01/2026/12/28/lt_Lithuania_TA_2026122812.txt"
    write_station_file(old, [Row.from_values("LTa", 25, 54, 1, 1.0), Row.from_values("LTb", 25, 55, 1, 2.0)])
    new = hourly_path(cfg, "lt", "TA", t)
    write_station_file(new, [Row.from_values("LTa", 25, 54, 1, 9.0)])
    other = root / "raw/hour01/2026/12/28/frost_Norway_TA_2026122812.txt"
    write_station_file(other, [Row.from_values("SN1", 10, 60, 1, 1.0)])
    old2 = root / "raw/day/2025/12/30/lv_Latvia_RR_06to06_20251230.txt"
    write_station_file(old2, [Row.from_values("LVx", 24, 57, 1, 0.5)])
    assert eu_move(cfg, 2016, dry_run=True)["lt_Lithuania merged"] == 1 and old.exists()
    st = eu_move(cfg, 2016)
    assert st["lt_Lithuania merged"] == 1 and st["lv_Latvia moved"] == 1
    assert not old.exists() and other.exists() and not old2.exists()
    got = {r.sourceId: r.value for r in read_station_file(new)}
    assert got == {"LTa": "9", "LTb": "2"}                 # newer file wins, missing station added
    assert (root / "eu/latvia/raw/day/2025/12/30/lv_Latvia_RR_06to06_20251230.txt").is_file()
