"""Netherlands (KNMI): made-up files with the structure seen on PPI on 2 Jan 2027."""

import datetime as dt
import json
import time
from pathlib import Path

import netCDF4
import numpy as np
import pytest
import requests

from feedcase.cli import main
from feedcase.config import ConfigError, load_config
from feedcase.http import Http, HttpError
from feedcase.providers import knmi as K
from feedcase.stationfile import read_station_file

from .fakes import FakeResponse

CONFIG = Path(__file__).resolve().parents[1] / "config" / "case_v3_storeB.toml"
H, M = dt.timedelta(hours=1), dt.timedelta(minutes=10)
IDS = ("0-20000-0-06260", "0-528-0-06213", "0-20000-0-78990")          # De Bilt, a platform, Bonaire
POS = ((5.1797, 52.0989, 1.9), (4.2933, 52.6978, 39.7), (-68.2758, 12.13, 2.1))
NOW = dt.datetime(2027, 1, 3, 22, 35)


def nc(tmp, t, values, ids=IDS):
    """values {variable: value per station, None = missing}"""
    p = tmp / "x.nc"
    with netCDF4.Dataset(p, "w") as d:
        d.createDimension("station", len(ids))
        d.createDimension("time", 1)
        for name, x in (("station", [i[-5:] for i in ids]), ("wsi", ids)):
            d.createVariable(name, str, ("station",))[:] = np.array(x, dtype=object)
        for k, name in enumerate(("lon", "lat", "height")):
            d.createVariable(name, "f8", ("station",))[:] = [POS[IDS.index(i)][k] for i in ids]
        v = d.createVariable("time", "f8", ("time",))
        v.units = "seconds since 1950-01-01"
        v[:] = (t - dt.datetime(1950, 1, 1)).total_seconds()
        for name, x in values.items():
            v = d.createVariable(name, "f8", ("station", "time"), fill_value=-9999.0)
            v[:] = np.array([[-9999.0 if y is None else y] for y in x])
    return p.read_bytes()


class Site:
    """The API (key needed, quota) and the download host (no key) on a dict of files."""

    def __init__(self, files=None, left=1000):
        self.f = files or {}             # {(kind, name): (bytes, lastModified)}
        self.left, self.asked = left, []
        self.requests = self.retried = 0

    def put(self, kind, name, data, modified="2027-01-03T10:00:00+00:00"):
        self.f[kind, name] = (data, modified)

    def get(self, url, params=None, headers=None):
        self.requests += 1
        params = params or {}
        kinds = {ds: k for k, (ds, _, _) in K.SETS.items()}
        if url.startswith("https://store.example/"):
            assert params["X-Amz-Signature"] == "a/b+c="
            kind, name = url.split("/")[-2:]
            self.asked.append(name)
            return FakeResponse(200, self.f[kind, name][0])
        self.left -= 1
        kind = kinds[url.split("/datasets/")[1].split("/")[0]]
        head = {"X-Ratelimit-Remaining": str(self.left), "X-Ratelimit-Reset": str(time.time() + 100)}
        if url.endswith("/url"):
            name = url.split("/")[-2]
            return FakeResponse(200, json.dumps({"temporaryDownloadUrl": f"https://store.example/{kind}/{name}?X-Amz-Signature=a%2Fb%2Bc%3D"}), head)
        names = sorted(n for k, n in self.f if k == kind and n > params["begin"])[:params["maxKeys"]]
        return FakeResponse(200, json.dumps({"files": [{"filename": n, "lastModified": self.f[kind, n][1]} for n in names]}), head)


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


def make(cfg, site):
    return K.Knmi(cfg, site, None, site)


def values(cfg, name):
    got = list(Path(cfg.paths["root"]).glob(f"eu/netherlands/raw/*/2*/*/*/{name}"))
    return {r.sourceId: r.value for r in read_station_file(got[0])} if got else {}


def ten(site, tmp, h, n=6, **more):
    """The 10-minute files of hour h: tx, tn, gff differ per file, the largest not at HH:00."""
    for j in range(n):
        t = h - (5 - j) * M
        v = {"ta": [5.04 + j, None, 25], "t10": [9, 7.4, 25], "rh": [90 + j, 80, 80], "pp": [1010.06, None, 1], "ff": [3.27, 12.36, 1],
             "dd": [123.4, 990, 1], "gff": [[4, 9.96, 5, 5, 5, 5][j], 20, 1], "tx": [6 - j * .1, None, 26], "tn": [4 + j * .1, None, 24],
             "R1H": [0.26, None, 9], **more}
        site.put("10min", f"KMDS__OPER_P___10M_OBS_L2_{t:%Y%m%d%H%M}.nc", nc(tmp, t, v))


def hour(site, tmp, h, validated=False, modified="2027-01-03T10:00:00+00:00", **v):
    kind = "hourly-validated" if validated else "hourly"
    site.put(kind, f"{K.SETS[kind][2]}{h - H:%Y%m%d-%H}.nc", nc(tmp, h, v), modified)


def test_ten_minute_files(cfg, tmp_path):
    site, h = Site(), dt.datetime(2027, 1, 3, 0)
    ten(site, tmp_path, h)
    ten(site, tmp_path, h + H)
    out = make(cfg, site).hourly(h, h)
    assert len(site.asked) == 6 and len(out) == 9                       # only the files of the hour, incl. 23:10 of the day before
    one = lambda c: values(cfg, f"knmi_Netherlands_{c}_2027010300.txt")  # noqa: E731
    assert one("TA") == {"KNMI06213": "7.4", "KNMI06260": "10"}         # t10 where there is no ta; Bonaire left out
    assert one("UU") == {"KNMI06213": "80", "KNMI06260": "95"}
    assert one("PR") == {"KNMI06260": "1010.1"} and one("RR_1") == {"KNMI06260": "0.3"}
    assert one("FF") == {"KNMI06213": "12.4", "KNMI06260": "3.3"}
    assert one("DD") == {"KNMI06260": "123"}                            # 990 = variable
    assert one("FG") == {"KNMI06213": "20", "KNMI06260": "10"}
    assert one("TAX_1") == {"KNMI06260": "6"} and one("TAN_1") == {"KNMI06260": "4"}
    path = next(Path(p) for p in out if "_TA_" in p)
    row = next(r for r in read_station_file(path) if r.sourceId == "KNMI06213")
    assert (row.lon, row.lat, row.z) == ("4.2933", "52.6978", "39.7")


def test_incomplete_hour(cfg, tmp_path):
    """Five of six files: no FG, TAX_1, TAN_1, the values at HH:00 are written."""
    site, h = Site(), dt.datetime(2027, 1, 3, 5)
    ten(site, tmp_path, h)
    del site.f["10min", "KMDS__OPER_P___10M_OBS_L2_202701030420.nc"]
    out = make(cfg, site).hourly(h, h)
    assert sorted(Path(p).name.split("_")[2] for p in out) == ["DD", "FF", "PR", "RR", "TA", "UU"]


@pytest.mark.parametrize("hourly_first", [True, False])
def test_main_source_wins_in_any_order(cfg, tmp_path, hourly_first):
    site, h = Site(), dt.datetime(2027, 1, 2, 0)
    ten(site, tmp_path, h)
    hour(site, tmp_path, h, T=[11.1, 7.9, 1], U=[77, 78, 1], P=[1000, None, 1], RH=[0.3, None, 1], FF=[3, 12, 1], DD=[120, 90, 1], FX=[10, 20, 1])
    steps = [lambda: make(cfg, site).hourly(h, h), lambda: make(cfg, site).changed(NOW.date())]
    for f in reversed(steps) if hourly_first else steps:
        f()
    one = lambda c: values(cfg, f"knmi_Netherlands_{c}_2027010200.txt")  # noqa: E731   file ...20270101-23 = hour 00 of the 2nd
    assert one("TA") == {"KNMI06213": "7.9", "KNMI06260": "11.1"} and one("PR")["KNMI06260"] == "1000"
    assert one("FF") == {"KNMI06213": "12.4", "KNMI06260": "3.3"}        # the finer wind stays
    assert one("DD") == {"KNMI06213": "90", "KNMI06260": "123"}          # a station without a 10-minute direction is filled
    assert one("TAX_1") == {"KNMI06260": "6"}


def test_changed_files(cfg, tmp_path):
    site, h = Site(), dt.datetime(2027, 1, 2, 12)
    hour(site, tmp_path, h, T=[1, 1, 1])
    hour(site, tmp_path, dt.datetime(2026, 12, 31, 12), T=[1, 1, 1])      # before files_since
    day = dt.datetime(2027, 1, 2)
    site.put("daily", "daily-observations-20270102.nc", nc(tmp_path, day + 24 * H, {"TG": [3.44, 4, 30], "TN": [0, 0, 0]}))
    line = "{:5d},{:<20}, {}, {},20270103,{:>6},     0\n"
    site.put("gauges", "regensom_2027010318.txt", (line.format(11, "WEST TERSCHELLING", 144, 598, 73) + line.format(550, "DE BILT, X", 141, 457, 0)
                                                  + line.format(551, "NO VALUE", 141, 457, "")).encode())
    out = make(cfg, site).changed(NOW.date())
    assert len(site.asked) == 3 and len(out) == 3
    assert values(cfg, "knmi_Netherlands_TAM_20270102.txt") == {"KNMI06213": "4", "KNMI06260": "3.4"}
    assert values(cfg, "knmi_Netherlands_RR_08to08_20270103.txt") == {"KNMIN11": "7.3", "KNMIN550": "0"}
    make(cfg, site).changed(NOW.date())
    assert len(site.asked) == 3                                           # nothing new
    hour(site, tmp_path, h, True, T=[2, None, 1])                         # the validated file: read, hides the other
    make(cfg, site).changed(NOW.date())
    assert site.asked[3:] == ["hourly-observations-validated-20270102-11.nc"]
    assert values(cfg, "knmi_Netherlands_TA_2027010212.txt") == {"KNMI06213": "1", "KNMI06260": "2"}
    hour(site, tmp_path, h, True, "2027-01-09T10:00:00+00:00", T=[5, None, 1])     # replaced
    make(cfg, site).changed(NOW.date())
    assert len(site.asked) == 5 and values(cfg, "knmi_Netherlands_TA_2027010212.txt")["KNMI06260"] == "5"


def test_quota_and_failure(cfg, tmp_path):
    """Newest first; stops when the quota is nearly used up; a failing file is asked again the next night."""
    site = Site(left=57)
    hs = [dt.datetime(2027, 1, 2, k) for k in (10, 11, 12, 13)]
    for h in hs:
        hour(site, tmp_path, h, T=[1, 1, 1])
    make(cfg, site).changed(NOW.date())                                   # 5 lists leave 52; 51, 50, 49 after three files
    assert [n[-5:-3] for n in site.asked] == ["12", "11", "10"]
    site.left = 1000
    site.put("hourly", "hourly-observations-20270102-09.nc", nc(tmp_path, hs[1], {"T": [1, 1, 1]}))     # wrong time inside
    k = make(cfg, site)
    with pytest.raises(K.KnmiError, match="time inside"):
        k.changed(NOW.date())
    state = json.loads((Path(cfg.paths["root"]) / "run/knmi_files.json").read_text())
    assert len(state) == 3


def test_paging(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(K, "PAGE", 2)
    site = Site()
    for k in range(5):
        site.put("hourly", f"hourly-observations-20270102-{k:02d}.nc", b"")
    site.put("hourly", "hourly-observations-20270105-00.nc", b"")
    assert len(make(cfg, site).files("hourly", "20270102", "20270103")) == 5
    assert len(make(cfg, site).files("hourly", "20270102", "20270105")) == 6


def test_history_waits_for_the_quota(cfg, tmp_path):
    site, slept = Site(left=4), []
    for k in (1, 2, 3):
        hour(site, tmp_path, dt.datetime(2020, 5, 1, k), True, T=[k, k, k])
    p = make(cfg, site)
    p.sleep = lambda s: (slept.append(s), setattr(site, "left", 1000))
    out = p.history("hourly", dt.datetime(2020, 5, 1, 1), dt.datetime(2020, 5, 1, 2), "hourly", say=lambda t: None)
    assert len(out) == 2 and len(slept) == 1 and 90 < slept[0] < 110
    assert values(cfg, "knmi_Netherlands_TA_2020050102.txt")["KNMI06260"] == "2"


def test_quota_exceeded_is_http_403(cfg):
    """The night job stops with a clear message; a download by hand waits."""
    class Full(Site):
        full = 2

        def get(self, url, params=None, headers=None):
            if self.full:
                self.full -= 1
                raise HttpError("https://api...: HTTP 403: '{ \"error\": \"Quota exceeded\" }'")
            return super().get(url, params, headers)
    with pytest.raises(K.KnmiError, match="quota"):
        make(cfg, Full()).changed(NOW.date())
    p, slept = make(cfg, Full()), []
    p.patient, p.sleep = True, slept.append
    assert p.files("hourly", "20270101", "20270102") == {} and slept == [600, 600]


def test_ids_must_be_unique(tmp_path):
    data = nc(tmp_path, NOW, {"T": [1, 2]}, ids=(IDS[0], IDS[0]))
    with pytest.raises(K.KnmiError, match="ids"):
        K.read_file(data, (0, 50, 8, 56))


def test_dutch_grid():
    """Against EPSG:28992 (pyproj)."""
    for (x, y), (lon, lat) in {(144000, 598000): (5.22196, 53.36826), (20000, 370000): (3.4512, 51.30316),
                               (190000, 310000): (5.88341, 50.77886), (270000, 580000): (7.10798, 53.19429)}.items():
        assert K.rd_to_lonlat(x, y) == pytest.approx((lon, lat), abs=3e-5)


def test_key(cfg, tmp_path, capsys):
    cfg.sections["knmi"]["credentials"] = str(tmp_path / "knmi.cfg")
    with pytest.raises(ConfigError, match="API key missing"):
        K.make_knmi(cfg, Site()).hourly(NOW, NOW)
    (tmp_path / "knmi.cfg").write_text('apikey = "SECRET"\n')
    p = K.make_knmi(cfg, Http())
    assert p.api_http.session.headers["Authorization"] == "SECRET" and p.api_http.session.max_redirects == 0
    assert "Authorization" not in p.http.session.headers                  # the download host never gets the key
    args = ["download", "--config", str(CONFIG), "--path", f"root={tmp_path}", "--provider", "knmi", "--what", "hourly"]
    assert main([*args, "--from", "2027-01-01T00", "--elements", "TA"]) == 2


def test_signature_never_logged(caplog):
    class Session(requests.Session):
        def get(self, url, **k):
            raise requests.ConnectionError("Max retries exceeded with url: /a/b.nc?X-Amz-Signature=SIGNED&x=1 (Caused by X)")
    with pytest.raises(HttpError) as e:
        Http(retries=2, session=Session(), sleep=lambda s: None).get("https://store.example/a/b.nc", {"X-Amz-Signature": "SIGNED"})
    assert "SIGNED" not in caplog.text + str(e.value) and "Caused by X" in caplog.text
