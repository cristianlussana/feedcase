"""FMI provider: parser, station list, hourly and daily files.

tests/data/fmi holds real FMI replies (downloaded on PPI 2026-12-12, step-0 X01/X02),
the CASE v2 station list and the CASE v2 files written for the same hour and days.
"""

import datetime as dt
import gzip
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.providers.fmi import (Fmi, FmiError, parse_multipointcoverage,
                                    read_station_list)
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(__file__).parent / "data" / "fmi"
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
EPOCH = dt.datetime(1970, 1, 1)

HEAD = """<?xml version="1.0" encoding="UTF-8"?>
<wfs:FeatureCollection xmlns:wfs="http://www.opengis.net/wfs/2.0"
 xmlns:gml="http://www.opengis.net/gml/3.2" xmlns:gmlcov="http://www.opengis.net/gmlcov/1.0"
 xmlns:swe="http://www.opengis.net/swe/2.0" xmlns:om="http://www.opengis.net/om/2.0"
 xmlns:target="http://xml.fmi.fi/namespace/om/atmosphericfeatures/1.1"
 xmlns:omso="http://inspire.ec.europa.eu/schemas/omso/3.0"
 xmlns:sams="http://www.opengis.net/samplingSpatial/2.0"
 xmlns:xlink="http://www.w3.org/1999/xlink">
<wfs:member><omso:GridSeriesObservation gml:id="obs-obs-1-1">
<om:featureOfInterest><sams:SF_SpatialSamplingFeature><sams:shape><gml:MultiPoint>
"""


def fmi_xml(stations, rows, fields):
    """stations: [(fmisid, lat, lon)]; rows: [(lat, lon, epoch, [values])]."""
    pts = "".join(
        f'<gml:pointMember><gml:Point gml:id="point-{sid}" srsName="x" srsDimension="2">'
        f'<gml:name>Station {sid}</gml:name><gml:pos>{lat} {lon} </gml:pos>'
        f'</gml:Point></gml:pointMember>\n' for sid, lat, lon in stations)
    pos = "\n".join(f"                {lat} {lon}  {t} " for lat, lon, t, _ in rows)
    vals = "\n".join("                " + " ".join(v) + " " for *_, v in rows)
    flds = "".join(f'<swe:field name="{f}" xlink:href="x"/>' for f in fields)
    return (HEAD + pts + "</gml:MultiPoint></sams:shape></sams:SF_SpatialSamplingFeature>"
            "</om:featureOfInterest><om:result><gmlcov:MultiPointCoverage>"
            "<gml:domainSet><gmlcov:SimpleMultiPoint gml:id=\"mp-1\" srsName=\"x\" srsDimension=\"3\">"
            f"<gmlcov:positions>\n{pos}\n</gmlcov:positions></gmlcov:SimpleMultiPoint></gml:domainSet>"
            "<gml:rangeSet><gml:DataBlock><gml:rangeParameters/>"
            f"<gml:doubleOrNilReasonTupleList>\n{vals}\n</gml:doubleOrNilReasonTupleList>"
            "</gml:DataBlock></gml:rangeSet><gml:coverageFunction><gml:CoverageMappingRule>"
            "<gml:ruleDefinition>Linear</gml:ruleDefinition></gml:CoverageMappingRule></gml:coverageFunction>"
            f"<gmlcov:rangeType><swe:DataRecord>{flds}</swe:DataRecord></gmlcov:rangeType>"
            "</gmlcov:MultiPointCoverage></om:result></omso:GridSeriesObservation></wfs:member>"
            "</wfs:FeatureCollection>").encode()


def epoch(t):
    return int((t - EPOCH).total_seconds())


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    c.sections["fmi"]["station_list"] = str(tmp_path / "stations.txt")
    return c


def test_station_list(tmp_path):
    p = tmp_path / "s.txt"
    p.write_text("Name \tFMISID \tLPNN\tWMO\tLat\tLon\tElevation \tGroups\tStarted\n"
                 "Hanko Russarö\t100932\t0001\t02982\t59.77\t22.95\t4\tweather\t1951\n"
                 "No elevation\t999\t\t\t60.0\t25.0\t\tweather\t2000\n"
                 "Saana\t102016\t\t\t69.04\t20.85\t1002\tweather\t2000\n")
    assert read_station_list(p) == {"100932": 4.0, "102016": 1002.0}


def test_parser_and_errors():
    x = fmi_xml([("1", "60.1", "25.0"), ("2", "61.0", "24.0")],
                [("60.1", "25.0", 1764590400, ["1.5", "NaN"]),
                 ("61.0", "24.0", 1764590400, ["-1.0", "3.0"])], ["t2m", "r_1h"])
    recs = parse_multipointcoverage(x)
    assert [(r.fmisid, r.time, r.values) for r in recs] == [
        ("1", dt.datetime(2025, 12, 1, 12), {"t2m": 1.5, "r_1h": None}),
        ("2", dt.datetime(2025, 12, 1, 12), {"t2m": -1.0, "r_1h": 3.0})]
    with pytest.raises(FmiError, match="FMI exception"):
        parse_multipointcoverage(b'<ExceptionReport><Exception><ExceptionText>Too many'
                                 b'</ExceptionText></Exception></ExceptionReport>')
    with pytest.raises(FmiError, match="not XML"):
        parse_multipointcoverage(b"<html")


def real_fmi(cfg, dem=None):
    """Fmi fed with the real responses of 2026-12-12 (step-0 X01/X02)."""
    xh = gzip.open(DATA / "hour_2026120112.xml.gz").read()
    xd = gzip.open(DATA / "day_20261130_20261202.xml.gz").read()
    cfg.sections["fmi"]["station_list"] = str(DATA / "station_list.txt")
    http = FakeHttp(lambda url, p: FakeResponse(200, xd if "daily" in p["storedquery_id"] else xh))
    return Fmi(cfg, http, dem), http


HOURLY_CODES = ("TA", "RR_1", "FF", "DD", "FG", "UU", "PR")


def test_real_station_list():
    elev = read_station_list(DATA / "station_list.txt")
    assert len(elev) > 400 and elev["100971"] == 3.0


def test_hourly_real_identical_to_casev2(cfg):
    """Real FMI reply for 2026-12-01T12 -> the CASE v2 files, byte for byte (no DEM:
    stations missing from the station list get z = NA, as CASE v2)."""
    fmi, http = real_fmi(cfg)
    t12 = dt.datetime(2026, 12, 1, 12)
    fmi.hourly(t12, t12)
    p = http.calls[0][1]
    assert p["storedquery_id"] == "fmi::observations::weather::multipointcoverage"
    assert p["starttime"] == p["endtime"] == "2026-12-01T12:00:00Z"
    assert p["bbox"] == "19.09,59.3,31.59,70.13"
    for code in HOURLY_CODES:
        name = f"fmi_Finland_{code}_2026120112.txt"
        out = Path(cfg.paths["root"]) / "raw/hour01/2026/12/01" / name
        assert out.read_bytes() == (DATA / "casev2" / name).read_bytes(), name
    assert fmi.no_elev == {"104590", "107565", "108020", "108040", "108133", "108346"}


def test_daily_real_matches_casev2(cfg):
    """Real FMI daily reply (stamps 2026-11-30..12-02) -> CASE v2 daily files of 12-01 and
    12-02. Only difference: one late precipitation station per day (FMI101248 rrday
    stamped 11-30, FMI101947 stamped 12-01) is in CASE v3 and not in CASE v2, which
    downloaded before they reported."""
    late = {"fmi_Finland_RR_20261201.txt": ["FMI101248:fmi;28.67649;61.36751;97;1.5"],
            "fmi_Finland_RR_20261202.txt": ["FMI101947:fmi;27.50995;67.10025;155;0"]}
    fmi, http = real_fmi(cfg)
    fmi.daily(dt.date(2026, 11, 30), dt.date(2026, 12, 2))
    assert http.calls[0][1]["storedquery_id"] == "fmi::observations::weather::daily::multipointcoverage"
    root = Path(cfg.paths["root"]) / "raw/day/2026/12"
    for d in ("01", "02"):
        for code in ("RR", "TAM", "TAN", "TAX"):
            name = f"fmi_Finland_{code}_202612{d}.txt"
            new = (root / d / name).read_text().splitlines()
            old = (DATA / "casev2" / name).read_text().splitlines()
            extra = [l for l in new if l not in old]
            assert extra == late.get(name, []), name
            new = [l for l in new if l not in extra]
            assert new == old, name


def test_hourly_real_with_dem(cfg):
    """With a DEM the 7 stations missing from the list get an elevation; nothing else changes."""
    class FakeDem:
        def elevation(self, lat, lon):
            return 123.0
    fmi, _ = real_fmi(cfg, FakeDem())
    t12 = dt.datetime(2026, 12, 1, 12)
    fmi.hourly(t12, t12)
    name = "fmi_Finland_TA_2026120112.txt"
    new = (Path(cfg.paths["root"]) / "raw/hour01/2026/12/01" / name).read_text().splitlines()
    old = (DATA / "casev2" / name).read_text().splitlines()
    diff = [(a, b) for a, b in zip(new, old) if a != b]
    assert len(new) == len(old) and len(diff) == 5
    assert all(a.split(";")[3] == "123" and b.split(";")[3] == "NA" for a, b in diff)


def test_hourly_request_split_and_dem(cfg, tmp_path):
    (tmp_path / "stations.txt").write_text("Name\tFMISID\tElevation\n")
    cfg.sections["fmi"]["max_hours"] = 24
    calls = []

    def route(url, p):
        calls.append((p["starttime"], p["endtime"]))
        t = dt.datetime.strptime(p["starttime"], "%Y-%m-%dT%H:%M:%SZ")
        return FakeResponse(200, fmi_xml([("7", "60.5", "25.5")],
                                         [("60.5", "25.5", epoch(t), ["2.0"] * 7)],
                                         ["t2m", "r_1h", "ws_10min", "wd_10min", "wg_10min", "rh", "p_sea"]))

    class FakeDem:
        def elevation(self, lat, lon):
            return 33.0

    fmi = Fmi(cfg, FakeHttp(route), FakeDem())
    fmi.hourly(dt.datetime(2026, 12, 1, 0), dt.datetime(2026, 12, 2, 5))
    assert calls == [("2026-12-01T00:00:00Z", "2026-12-01T23:00:00Z"),
                     ("2026-12-02T00:00:00Z", "2026-12-02T05:00:00Z")]
    f = tmp_path / "case_real_v3/raw/hour01/2026/12/02/fmi_Finland_TA_2026120200.txt"
    assert f.read_text() == "sourceId;lon;lat;z;value\nFMI7:fmi;25.5;60.5;33;2\n"
    assert fmi.no_elev == {"7"}


def test_daily_labels(cfg, tmp_path):
    (tmp_path / "stations.txt").write_text("Name\tFMISID\tElevation\n100971\t100971\t4\n")
    fields = ["tday", "rrday", "tmin", "tmax"]
    rows = [("60.17", "24.95", epoch(dt.datetime(2026, 12, 1)), ["0.5", "-1.0", "-2.1", "3.0"]),
            ("60.17", "24.95", epoch(dt.datetime(2026, 12, 2)), ["1.5", "4.2", "NaN", "3.5"])]
    x = fmi_xml([("100971", "60.17", "24.95")], rows, fields)
    http = FakeHttp(lambda url, p: FakeResponse(200, x))
    Fmi(cfg, http).daily(dt.date(2026, 12, 1), dt.date(2026, 12, 2))
    assert http.calls[0][1]["storedquery_id"] == "fmi::observations::weather::daily::multipointcoverage"
    base = tmp_path / "case_real_v3/raw/day/2026/12"
    val = lambda d, c: (base / d / f"fmi_Finland_{c}_202612{d}.txt").read_text().splitlines()[1].split(";")[-1]
    assert val("01", "TAM") == "0.5" and val("02", "TAM") == "1.5"
    assert val("02", "RR") == "0" and val("03", "RR") == "4.2"      # rrday of S -> RR_{S+1}
    assert not (base / "01" / "fmi_Finland_RR_20261201.txt").exists()
    assert val("01", "TAN") == "-2.1" and not (base / "02" / "fmi_Finland_TAN_20261202.txt").exists()
    assert val("02", "TAX") == "3.5"


def test_dem_file_if_present():
    """Real DEM (only where the file exists, e.g. PPI): nearest cell, None outside."""
    path = load_config(CONFIG).get("dem", "file")
    if not Path(path).exists():
        pytest.skip("DEM file not available here")
    from feedcase.dem import Dem
    d = Dem(path, 2.0)
    assert d.elevation(69.0428, 20.851) == 778.0
    assert d.elevation(59.9423, 10.72) == 93.0
    assert d.elevation(59.3, 31.59) is None
