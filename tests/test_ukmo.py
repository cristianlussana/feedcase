"""Met Office live stream `ukmo`: files and replies shaped as in the step 0 on PPI (29 Dec 2026)."""

import csv
import datetime as dt
import json
import math
from pathlib import Path

import netCDF4
import numpy as np
import pytest

from feedcase.config import load_config
from feedcase.dem import DemChain, DemLatLon, great_circle_km
from feedcase.providers.ukmo import FIELDS, KNOT, STATIONS, Ukmo, accept, api_offset, hour_values, make_ukmo
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
M, H = dt.timedelta(minutes=1), dt.timedelta(hours=1)
D = dt.datetime(2026, 12, 28)
HEAD = "name,id,src_id,lon,lat,z,geohash\n"
GOOD = '{"good": []}'
UUID = "769532d4-8582-4d05-af22-7296decbb7e6"


def suspect(text):
    return json.dumps({"suspect": [f'1 case(s) of "qc {text}"']})


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config" / "case_v3_storeB.toml")
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    empty = tmp_path / "no_stations.csv"
    empty.write_text(HEAD)
    c.sections["ukmo"]["station_table"] = str(empty)
    return c


def temp(t):
    """A temperature that identifies the minute."""
    k = (t - D) / M
    return 8 + 5 * math.sin(k / 97) + 2 * math.sin(k / 13) + math.sin(k / 3.1)


def bucket_file(name, lon, lat, hour, minutes=range(60)):
    head = "timestep|name|longitude|latitude|" + "|".join(f"{v}|{v}_qc" for v in FIELDS.values())
    out = [head]
    for k in minutes:
        t = hour + k * M
        v = {"TA": f"{temp(t):.5f}", "UU": "100.4" if k == 0 else "95", "FF": "20", "DD": "350" if k % 2 else "10",
             "RR": "0.2" if k in (0, 30) else "0.0"}
        q = {"UU": suspect("range check failed: expected value between 15 and 100") if k == 0 else GOOD}
        out.append(f"{t:%Y-%m-%dT%H:%M:00Z}|{name}|{lon}|{lat}|" + "|".join(f"{v[c]}|{q.get(c, GOOD)}" for c in FIELDS))
    return "\n".join(out)


class Bucket:
    def __init__(self):
        self.files = {}      # key -> (content, upload time)

    def add(self, name, lon, lat, hour, mod=None, minutes=range(60), uuid=UUID):
        a, b = hour + minutes[0] * M, hour + minutes[-1] * M
        key = f"{hour + H:%Y%m%d%H}59_{a:%Y%m%d%H%M}_{b:%Y%m%d%H%M}/{name}_automatic_weather_station_{uuid}.csv"
        self.files[key] = (bucket_file(name, lon, lat, hour, minutes), mod or hour + 2 * H)

    def __call__(self, url, params):
        if "list-type" in params:
            keys = sorted(k for k in self.files if k.startswith(params.get("prefix", "")))
            i = int(params.get("continuation-token", 0))
            xml = "".join(f"<Contents><Key>{k}</Key><LastModified>{self.files[k][1]:%Y-%m-%dT%H:%M:%S}.000Z"
                          "</LastModified></Contents>" for k in keys[i:i + 2])
            more = f"<NextContinuationToken>{i + 2}</NextContinuationToken>" if i + 2 < len(keys) else ""
            return FakeResponse(200, '<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">'
                                + xml + more + "</ListBucketResult>")
        return FakeResponse(200, self.files[url.split("amazonaws.com/")[1]][0])


def value(cfg, code, hour, sid="UKMOdyce"):
    p = Path(cfg.paths["root"]) / f"eu/uk/raw/hour01/{hour:%Y/%m/%d}/ukmo_UK_{code}_{hour:%Y%m%d%H}.txt"
    return {r.sourceId: r for r in read_station_file(p)}.get(sid) if p.exists() else None


def test_accept():
    assert accept("TA", "5.1", GOOD) == 5.1 and accept("TA", "", GOOD) is None
    assert accept("UU", "100.7", suspect("range check failed: expected value between 15 and 100")) == 100
    assert accept("UU", "3", suspect("range check failed: expected value between 15 and 100")) is None
    assert accept("TA", "5", suspect("consistency check failed: expected dew_point_humidity_mean to be below x")) == 5
    assert accept("TA", "5", suspect("step check failed: expected step below 3")) is None
    assert accept("UU", "80", suspect("persistence check failed: expected variation above 0")) is None
    assert accept("TA", "5", '{"suspect": ["missing previous data required for qc checks"]}') == 5
    assert accept("TA", "5", '{"bad": []}') is None and accept("TA", "5", "{broken") is None


def test_hour_values_limits():
    m = {D + H - k * M: {"TA": 5.0, "RR": 0.1, "FF": 10.0, "DD": 90.0} for k in range(60)}
    v = hour_values(m, D + H)
    assert v["RR_1"] == pytest.approx(6.0) and v["FF"] == pytest.approx(10 * KNOT) and v["DD"] == pytest.approx(90)
    for k in range(6):
        del m[D + H - (k + 20) * M]
    assert "RR_1" in hour_values(m, D + H)                     # 54 of 60
    del m[D + H - 40 * M]
    assert not {"RR_1", "TAX_1", "TAN_1"} & set(hour_values(m, D + H))
    del m[D + H - 1 * M], m[D + H - 2 * M]
    assert "FF" not in hour_values(m, D + H)                   # 8 of 10
    calm = {D - k * M: {"FF": 0.0, "DD": 0.0} for k in range(10)}
    assert hour_values(calm, D) == {"FF": 0.0}                 # no direction in calm


def test_hourly(cfg):
    b = Bucket()
    for h in range(4):
        b.add("dyce", -2.2, 57.21, D + h * H)
        b.add("mount_kent_falkland_islands", -58.11, -51.67, D + h * H)
    # hour 2 of a second station in two pieces, the second one with a single minute
    b.add("okehampton", -4.0, 50.7, D + H)
    b.add("okehampton", -4.0, 50.7, D + 2 * H, minutes=range(59))
    b.add("okehampton", -4.0, 50.7, D + 2 * H, minutes=[59], uuid=UUID.replace("7", "8"))
    http = FakeHttp(b)
    out = Ukmo(cfg, http).hourly(D + H, D + 3 * H)
    assert sorted({Path(p).name.split("_")[2] for p in out}) == ["DD", "FF", "RR", "TA", "TAN", "TAX", "UU"]
    t = D + 2 * H
    assert value(cfg, "TA", t).value == f"{round(temp(t) + 1e-9, 1):g}"
    assert value(cfg, "UU", t).value == "100"
    assert value(cfg, "FF", t).value == "10.3"                 # 20 knots
    assert value(cfg, "DD", t).value == "360"                  # mean of 350 and 10
    assert value(cfg, "RR_1", t).value == "0.4"                # minutes 1:30 and 2:00, not 1:00
    x = [temp(t - k * M) for k in range(60)]
    assert float(value(cfg, "TAX_1", t).value) == pytest.approx(max(x), abs=0.051)
    assert float(value(cfg, "TAN_1", t).value) == pytest.approx(min(x), abs=0.051)
    assert value(cfg, "TA", t, "UKMOokehampton") and value(cfg, "RR_1", t, "UKMOokehampton")
    assert value(cfg, "RR_1", D + H, "UKMOokehampton") is None  # no file of hour 0: 1 of 60 minutes
    assert value(cfg, "TA", t, "UKMOmount_kent_falkland_islands") is None
    # an hour without files gives nothing
    assert Ukmo(cfg, http).hourly(D + 9 * H, D + 9 * H) == {}


def test_station_table_and_dem(cfg, tmp_path):
    tab = tmp_path / "ukmo_stations.csv"
    tab.write_text(HEAD + "dyce,UKMO161,161,-2.20634,57.2059,65,gfnmmy\n")
    cfg.sections["ukmo"]["station_table"] = str(tab)
    b = Bucket()
    for h in (0, 1):
        b.add("dyce", -2.2, 57.21, D + h * H)
        b.add("lerwick", -1.18, 60.14, D + h * H)

    class Dem:
        def elevation(self, lat, lon):
            assert (lat, lon) == (60.14, -1.18)
            return 82.0
    p = Ukmo(cfg, FakeHttp(b), Dem())
    p.hourly(D + H, D + H)
    r = value(cfg, "TA", D + H, "UKMO161")
    assert (r.lon, r.lat, r.z) == ("-2.20634", "57.2059", "65")
    r = value(cfg, "TA", D + H, "UKMOlerwick")
    assert (r.lon, r.lat, r.z) == ("-1.18", "60.14", "82") and p.unknown == {"lerwick"}


def test_late(cfg):
    b = Bucket()
    for h in range(6):
        b.add("dyce", -2.2, 57.21, D + h * H)
        b.add("westonbirt", -2.2, 51.6, D + h * H, mod=D + (100 if h in (2, 3) else h + 2) * H)
    out = Ukmo(cfg, FakeHttp(b)).late(D + 99 * H)
    hours = {Path(p).stem[-2:] for p in out if "_TA_" in p}
    assert hours == {"02", "03", "04"}                          # hour 4 needs the minutes of hour 3
    assert value(cfg, "RR_1", D + 4 * H, "UKMOwestonbirt").value == "0.4"
    assert value(cfg, "TA", D + 2 * H, "UKMOdyce") is None      # only the stations with late files


def test_api(cfg, tmp_path):
    now = D + 20 * H + 20 * M
    tab = tmp_path / "t.csv"
    tab.write_text(HEAD + "dyce,UKMO161,161,,,,g10\nheathrow,UKMO708,708,,,,g40\nodd,UKMO1,1,,,,gxx\ngone,UKMO2,2,,,,gzz\n")
    cfg.sections["ukmo"]["station_table"] = str(tab)
    b = Bucket()
    for h in range(20):
        for n, lon, lat in (("dyce", -2.2, 57.21), ("heathrow", -.45, 51.48), ("odd", 0.0, 52.0)):
            b.add(n, lon, lat, D + h * H)
    off = {"g10": -10, "g40": 40}

    def api(url, params):
        g = url.rsplit("/", 1)[1]
        obs = [{"datetime": f"{t:%Y-%m-%dT%H:%M:%SZ}", "mslp": 1000 + t.hour, "wind_gust": 10.4,
                "temperature": round(temp(t + off[g] * M), 2) if g in off else 5.0}
               for t in (D + h * H for h in range(1, 21))]
        return FakeResponse(200, json.dumps(obs))
    p = Ukmo(cfg, FakeHttp(b), api_http=FakeHttp(api))
    out = p.api(now)
    assert out and p.no_offset == ["odd"] and p.api_http.requests == 3     # "gone" has no files: not asked
    assert value(cfg, "PR", D + 12 * H, "UKMO161").value == "1012"         # 11:50 -> 12
    assert value(cfg, "PR", D + 13 * H, "UKMO708").value == "1012"         # label 12 = 12:40 -> 13
    assert value(cfg, "FG", D + 12 * H, "UKMO161").value == "10.4"
    assert value(cfg, "PR", D + 20 * H, "UKMO161") is None                 # the newest label may still change
    assert value(cfg, "TA", D + 12 * H, "UKMO161") is None


def test_api_offset_needs_a_clear_answer():
    mins = {D + k * M: {"TA": 5.0} for k in range(-600, 1200)}
    assert api_offset({D + h * H: 5.0 for h in range(12)}, mins) is None   # constant: every offset fits
    mins = {D + k * M: {"TA": temp(D + k * M)} for k in range(-600, 1200)}
    ta = {D + h * H: round(temp(D + h * H - 10 * M), 2) for h in range(12)}
    assert api_offset(ta, mins) == -10
    assert api_offset(dict(list(ta.items())[:5]), mins) is None


def test_key_only_in_the_header(cfg, tmp_path):
    f = tmp_path / "dh.cfg"
    f.write_text('apikey = "abc.DEF-1"\n')
    cfg.sections["ukmo"]["credentials"] = str(f)
    bucket = FakeHttp(Bucket())
    p = make_ukmo(cfg, bucket)
    assert p.api_http.session.headers["apikey"] == "abc.DEF-1" and p.http is bucket
    f.unlink()
    assert make_ukmo(cfg, bucket).api_http is None


@pytest.mark.parametrize("down", [True, False])
def test_dem_latlon(tmp_path, down):
    f = tmp_path / "dem.nc"
    with netCDF4.Dataset(f, "w") as ds:
        lat = np.arange(50, 52, 0.01)[::-1 if down else 1]
        lon = np.arange(-3, 2, 0.01)
        ds.createDimension("lat", len(lat))
        ds.createDimension("lon", len(lon))
        ds.createVariable("lat", "f8", ("lat",))[:] = lat
        ds.createVariable("lon", "f8", ("lon",))[:] = lon
        z = ds.createVariable("surface_altitude", "i2", ("lat", "lon"), fill_value=-32768)
        z.standard_name = "surface_altitude"
        v = np.ma.masked_less((lat[:, None] - 50) * 100 + (lon[None, :] + 3) * 1000, 5)
        z[:] = np.ma.masked_array(np.rint(v), v.mask)
    d = DemLatLon(str(f))
    assert d.elevation(51.234, -1.5) == pytest.approx(123 + 1500, abs=1)
    assert d.elevation(56.0, -1.5) is None and d.elevation(50.0, -3.0) is None

    class First:
        def elevation(self, lat, lon):
            return 7.0 if lat > 51.5 else None
    c = DemChain(First(), d)
    assert c.elevation(51.6, 0.0) == 7.0 and c.elevation(51.234, -1.5) == d.elevation(51.234, -1.5)


def geohash_centre(text):
    lat, lon, even = [-90.0, 90.0], [-180.0, 180.0], True
    for ch in text:
        n = "0123456789bcdefghjkmnpqrstuvwxyz".index(ch)
        for bit in (16, 8, 4, 2, 1):
            box = lon if even else lat
            box[0 if n & bit else 1] = sum(box) / 2
            even = not even
    return sum(lat) / 2, sum(lon) / 2


def test_shipped_station_table():
    """The ids must never change: MIDAS history and live files share them."""
    with open(STATIONS, newline="") as f:
        t = {r["name"]: r for r in csv.DictReader(f)}
    ids = [r["id"] for r in t.values()]
    assert len(t) == 253 and len(set(ids)) == len(ids)
    for r in t.values():
        assert r["id"].startswith("UKMO") and ";" not in r["id"]
        assert not r["src_id"] or r["id"] == f"UKMO{r['src_id']}"
        assert -11 <= float(r["lon"]) <= 3 and 49 <= float(r["lat"]) <= 61.5
    assert t["lerwick"]["id"] == "UKMO9" and t["heathrow"]["id"] == "UKMO708"
    assert t["cairngorm_summit"]["id"] == "UKMO117" and t["cairngorm_summit_b"]["id"] == "UKMO117b"
    assert t["ronaldsway"]["id"] == "UKMOronaldsway"
    geo = [r["geohash"] for r in t.values() if r["geohash"]]
    for r in t.values():                                              # the API station is this station
        if r["geohash"]:
            lat, lon = geohash_centre(r["geohash"])
            assert great_circle_km(lat, lon, float(r["lat"]), float(r["lon"])) < 2.0, r
    assert len(set(geo)) == len(geo) and 100 <= len(geo) <= 170       # two API rounds a day <= 360 calls
