"""France (mf): replies shaped as in the step-0 runs of 31 Dec 2026."""

import datetime as dt
import gzip
import json
from pathlib import Path

import pytest

from feedcase.config import ConfigError, load_config
from feedcase.http import HttpError
from feedcase.providers.meteofrance import MeteoFrance, make_meteofrance, period_of, station_id
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
H = dt.datetime(2026, 12, 31, 15)
LIVE = "lat;lon;geo_id_insee;reference_time;insert_time;validity_time;t;td;tx;tn;u;dd;ff;fxy;ddraf;raf;rr1;pres;pmer"
HOR = ("NUM_POSTE;NOM_USUEL;LAT;LON;ALTI;AAAAMMJJHH;RR1;QRR1;FF;QFF;DD;QDD;FXI;QFXI;FXI3S;QFXI3S;T;QT;TN;QTN;TX;QTX;"
       "U;QU;PMER;QPMER")
QUO = "NUM_POSTE;NOM_USUEL;LAT;LON;ALTI;AAAAMMJJ;RR;QRR;TN;QTN;TX;QTX;TM;QTM"


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config" / "case_v3_storeB.toml")
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    c.sections["mf"]["credentials"] = str(tmp_path / "meteofrance.cfg")
    return c


class Dem:
    def elevation(self, lat, lon):
        return 100.0


def value(cfg, name):
    p = next((Path(cfg.paths["root"]) / "eu/france/raw").rglob(name), None)
    return {r.sourceId: r.value for r in read_station_file(p)} if p else None


def api(url, p):
    if url.endswith("/liste-stations"):
        return FakeResponse(200, "Id_station;Id_omm;Nom_usuel;Latitude;Longitude;Altitude;Date_ouverture;Pack\n"
                                 "01014002;;ARB\xc9NT;46.278167;5.669000;534;2003-10-01;RADOME\n"
                                 "97100001;;X;16.0;-61.0;5;2003-10-01;RADOME\n".encode("latin-1"))
    assert url.endswith("/paquet/stations/horaire") and p["format"] == "csv"
    t = p["date"]
    if t == "2026-12-31T16:00:00Z":                            # newest hour: header only
        return FakeResponse(200, LIVE + "\n")
    assert t == "2026-12-31T15:00:00Z"
    return FakeResponse(200, "\n".join([
        LIVE,
        f"46.278167;5.669;01014002;{t};{t};{t};285.25;280.0;286.05;284.95;80;200;3.14;5;210;9.0;-0.1;95000;101325",
        f"48.0;-4.0;29075001;{t};{t};{t};280.15;;;;;;;;;;1.2;;",          # not in the list; most fields empty
        f"16.0;-61.0;97100001;{t};{t};{t};300.0;;;;;;;;;;0;;",           # overseas
        f"47.0;2.0;18000001;{t};{t};2026-12-31T14:00:00Z;280.0;;;;;;;;;;0;;",      # another hour
    ]) + "\n")


def test_live(cfg):
    http = FakeHttp(api)
    out = MeteoFrance(cfg, FakeHttp(None), Dem(), http).hourly(H, H + dt.timedelta(hours=1))
    s = "_2026123115.txt"
    assert len(out) == 9 and http.requests == 3
    assert value(cfg, "mf_France_TA" + s) == {"MF01014002": "12.1", "MF29075001": "7"}
    want = {"UU": "80", "PR": "1013.3", "FF": "3.1", "DD": "200", "FG": "9", "TAX_1": "12.9", "TAN_1": "11.8"}
    for code, v in want.items():
        assert value(cfg, f"mf_France_{code}{s}") == {"MF01014002": v}, code
    assert value(cfg, "mf_France_RR_1" + s) == {"MF01014002": "0", "MF29075001": "1.2"}
    rows = {r.sourceId: r.z for r in read_station_file(next(Path(cfg.paths["root"]).rglob("mf_France_TA_*")))}
    assert rows == {"MF01014002": "534", "MF29075001": "100"}           # list; DEM where not listed


def test_key(cfg, tmp_path):
    p = make_meteofrance(cfg, FakeHttp(None))
    with pytest.raises(ConfigError):                                    # live needs the key, the archive does not
        p.hourly(H, H)
    (tmp_path / "meteofrance.cfg").write_text('apikey = "abc.def=="\n')
    s = make_meteofrance(cfg, FakeHttp(None)).api_http.session
    assert s.headers["apikey"] == "abc.def==" and s.max_redirects == 0


def test_names():
    assert period_of("HOR_departement_35_periode_1910-1919") == ("35", 1910, 1919, "1910-1919")
    assert period_of("QUOT-COMP_departement_07_periode_avant-1949_RR-T-Vent") == ("07", 0, 1949, "avant-1949")
    assert period_of("H_descriptif_champs.csv") is None
    assert (station_id("1089001"), station_id("01014002"), station_id("x")) == ("01089001", "01014002", None)


def hor(sid, stamp, t, q="1", rr="0.2"):
    return f"{sid};X;48;-4;10;{stamp};{rr};1;3.0;1;200;1;9.9;1;8.5;12;{t};{q};{t - 1:.1f};1;{t + 1:.1f};1;80;1;;"


def quo(sid, day, rr, tn="1.0", tx="9.0", tm="5.0", q="1"):
    return f"{sid};X;48;-4;10;{day};{rr};{q};{tn};1;{tx};1;{tm};1"


def gouv(sets, seen):
    """sets {slug end: {title: [lines]}}"""
    def route(url, p):
        for end, files in sets.items():
            if url.endswith(f"/{end}/"):
                return FakeResponse(200, json.dumps({"resources": [
                    {"title": t, "latest": f"https://x/{t}", "url": "old", "last_modified": "2026-12-31T06:50:00"}
                    for t in files] + [{"title": "descriptif.pdf", "url": "u"}]}))
            for t, lines in files.items():
                if url == f"https://x/{t}":
                    seen.append(t)
                    return FakeResponse(200, gzip.compress(("\n".join(lines) + "\n").encode())) if lines else FakeResponse(404)
        raise AssertionError(url)
    return route


def daily_sets(**extra):
    q = "donnees-climatologiques-de-base-quotidiennes"
    return {q: {"QUOT_departement_29_periode_avant-1949_RR-T-Vent": [QUO, quo("29075001", "19491231", "7.5")],
                "QUOT_departement_29_periode_1950-2024_RR-T-Vent": [QUO, quo("29075001", "19500101", "3.0")],
                "QUOT_departement_29_periode_2025-2026_RR-T-Vent": [
                    QUO, quo("29075001", "20261228", "1.0"), quo("29075001", "20261229", "2.5"),
                    quo("29075002", "20261229", "88.0", q="2")],
                "QUOT_departement_29_periode_2025-2026_autres-parametres": None,
                "QUOT_departement_974_periode_2025-2026_RR-T-Vent": None, **extra},
            q + "-stations-complementaires": {
                "QUOT-COMP_departement_29_periode_2025-2026_RR-T-Vent": [QUO, quo("29999001", "20261229", "4.0", "", "", "")]}}


def test_recent_daily_case_days(cfg):
    seen = []
    p = MeteoFrance(cfg, FakeHttp(gouv(daily_sets(), seen)))
    p.recent("daily", dt.date(2026, 12, 29), dt.date(2026, 12, 31))
    assert len(seen) == 2 and all("2025-2026_RR" in t for t in seen)
    # RR and TX of the 29th (06->06, start day) belong to the 30th; TN and TM keep their day; code 2 left out
    assert value(cfg, "mf_France_RR_20261230.txt") == {"MF29075001": "2.5", "MF29999001": "4"}
    assert value(cfg, "mf_France_RR_20261229.txt") == {"MF29075001": "1"}
    assert value(cfg, "mf_France_TAXRR_20261230.txt")["MF29075001"] == "9"
    assert value(cfg, "mf_France_TAN_20261229.txt")["MF29075001"] == "1"
    assert value(cfg, "mf_France_TAM_20261229.txt")["MF29075001"] == "5"
    assert value(cfg, "mf_France_TAN_20261228.txt") is None                   # before the span
    assert value(cfg, "mf_France_TAX_20261230.txt") is None                   # never TAX


def test_january(cfg):
    """In January the newest file is still used when its name has only last year's period."""
    sets = daily_sets()
    fs = next(iter(sets.values()))
    fs["QUOT_departement_29_periode_2025-2026_RR-T-Vent"].append(quo("29075001", "20270112", "6.0"))
    MeteoFrance(cfg, FakeHttp(gouv(sets, []))).recent("daily", dt.date(2027, 1, 10), dt.date(2027, 1, 14))
    assert value(cfg, "mf_France_RR_20270113.txt") == {"MF29075001": "6"}


def test_recent_reports_failures(cfg):
    sets = daily_sets(**{"QUOT_departement_31_periode_2025-2026_RR-T-Vent": None})      # 404: 1 of 3 files
    with pytest.raises(RuntimeError, match="1 of 3"):
        MeteoFrance(cfg, FakeHttp(gouv(sets, []))).recent("daily", dt.date(2026, 12, 29), dt.date(2026, 12, 31))
    assert value(cfg, "mf_France_RR_20261230.txt")                            # the others are written


def test_history_daily_over_periods(cfg, tmp_path):
    seen, cache = [], tmp_path / "cache"
    p = MeteoFrance(cfg, FakeHttp(gouv(daily_sets(), seen)))
    p.history("daily", dt.date(1950, 1, 1), dt.date(1950, 1, 2), cache)
    assert value(cfg, "mf_France_RR_19500101.txt") == {"MF29075001": "7.5"}   # from 31 Dec 1949
    assert value(cfg, "mf_France_RR_19500102.txt") == {"MF29075001": "3"}
    assert value(cfg, "mf_France_TAN_19500101.txt") == {"MF29075001": "1"}
    n = len(seen)
    MeteoFrance(cfg, FakeHttp(gouv(daily_sets(), seen))).history("daily", dt.date(1950, 1, 1), dt.date(1950, 1, 2), cache)
    assert len(seen) == n == 2 and not list(cache.glob("*.part"))             # every file downloaded once


def test_hourly_archive_and_history(cfg, tmp_path):
    h = "donnees-climatologiques-de-base-horaires"
    sets = {h: {"HOR_departement_29_periode_2010-2019": [
                    HOR, hor("29075001", "2015013123", 8.0), hor("29075001", "2015020100", 9.0),
                    hor("29075002", "2015020100", 9.0, q="2"), "cut;line"]},
            h + "-stations-complementaires": {"HOR-COMP_departement_29_periode_2010-2019": [
                    HOR, "29999001;X;48;-4;10;2015020100;1.4;1;" + ";" * 17]}}
    a, b = dt.datetime(2015, 1, 31, 23), dt.datetime(2015, 2, 1, 0)
    p = MeteoFrance(cfg, FakeHttp(gouv(sets, [])))
    p.history("hourly", a, b, tmp_path / "cache")
    assert value(cfg, "mf_France_TA_2015013123.txt") == {"MF29075001": "8"}
    assert value(cfg, "mf_France_TA_2015020100.txt") == {"MF29075001": "9"}   # code 2 left out, other columns kept
    assert value(cfg, "mf_France_UU_2015020100.txt") == {"MF29075001": "80", "MF29075002": "80"}
    assert value(cfg, "mf_France_FG_2015020100.txt")["MF29075001"] == "8.5"   # FXI3S (code 12 kept), not FXI
    assert value(cfg, "mf_France_RR_1_2015020100.txt") == {"MF29075001": "0.2", "MF29075002": "0.2", "MF29999001": "1.4"}
    assert value(cfg, "mf_France_PR_2015020100.txt") is None
    first = {q.name: q.read_bytes() for q in Path(cfg.paths["root"]).rglob("mf_France_*")}
    p.recent("hourly", a, b)                                                  # the weekly round gives the same files
    assert first == {q.name: q.read_bytes() for q in Path(cfg.paths["root"]).rglob("mf_France_*")}


def test_history_download_failure_leaves_no_cache(cfg, tmp_path):
    h = "donnees-climatologiques-de-base-horaires"
    sets = {h: {"HOR_departement_29_periode_2010-2019": None},
            h + "-stations-complementaires": {"HOR-COMP_departement_29_periode_2010-2019": [HOR]}}
    with pytest.raises((RuntimeError, HttpError)):
        MeteoFrance(cfg, FakeHttp(gouv(sets, []))).history("hourly", H.replace(year=2015), H.replace(year=2015), tmp_path / "c")
    assert not [d for d in (tmp_path / "c").iterdir() if not d.name.endswith(".part")]
