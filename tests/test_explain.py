"""feedcase compare --explain: labels from Frost v1 replies (no network)."""

import datetime as dt
import json
from pathlib import Path

from tests.fakes import FakeHttp, FakeResponse
from feedcase.compare import compare_day
from feedcase.config import load_config
from feedcase.explain import explain_day, needs
from feedcase.stationfile import Row, write_station_file

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
DAY = dt.date(2026, 12, 12)
LOC = [{"from": "1900-01-01T00:00:00Z", "to": "9999-01-01T00:00:00Z",
        "value": {"longitude": "10.0", "latitude": "60.0", "elevation(masl/hs)": "100"}}]


def series(st, el, level, sensor, obs, loc=True):
    return {"header": {"id": {"stationid": st, "level": level, "sensor": sensor, "typeid": 501},
                       "extra": {"element": {"id": el}, "station": {"location": LOC if loc else []},
                                 "timeseries": {"timeresolution": "PT1H"}}},
            "observations": [{"time": t, "body": {"value": str(v), "qualitycode": q}} for t, v, q in obs]}


T = "2026-12-12T12:00:00Z"
REPLY = {"data": {"tseries": [
    series(1, "air_temperature", 200, 0, [(T, 1.0, 0)]),                 # present
    series(2, "air_temperature", 200, 0, [(T, 1.0, 4)]),                 # qc dropped
    series(3, "air_temperature", 200, 1, [(T, 1.0, 0)]),                 # other sensor
    series(4, "air_temperature", 200, 0, [("2026-12-12T11:00:00Z", 1.0, 0)]),  # no value at 12
    series(6, "air_temperature", 200, 0, [(T, 1.0, 0)], loc=False),      # no location
]}}


def put(root, kind, name, ids):
    write_station_file(root / "raw" / kind / "2026/12/12" / name,
                       [Row.from_values(f"METSN{i}:0", 10.0, 60.0, 5, 1.0) for i in ids])


def test_needs():
    assert needs("hour01", "TA", "2026121212")[0].times == frozenset({T})
    assert len(needs("hour01", "RR_010", "2026121212")[0].times) == 6
    tx = needs("day", "TAX", "20261212")
    assert tx[0].count == 2 and len(tx[1].times) == 144 and min(tx[1].times) == "2026-12-11T18:10:00Z"
    assert needs("day", "TAMRR", "20261212") is None


def test_explain_day(tmp_path):
    cfg = load_config(CONFIG)
    cfg.override_paths([f"root={tmp_path}/case_real_v3"])
    v2, v3 = tmp_path / "case_real_v2", Path(cfg.paths["root"])
    cfg.sections["compare"]["v2_root"] = str(v2)
    cfg.sections["compare"]["known_missing"] = []
    ta = "frost_Norway_TA_2026121212.txt"
    put(v2, "hour01", ta, [1, 2, 3, 4, 5, 6, 9])
    put(v3, "hour01", ta, [9])
    put(v2, "day", "frost_Norway_TAMRR_20261212.txt", [7])
    put(v3, "day", "frost_Norway_TAMRR_20261212.txt", [9])
    compare_day(cfg, DAY)

    def route(url, params):
        assert "stationids" in params and params["qualitycodes"] == "all"
        if url.endswith("/obs/base/get"):
            return FakeResponse(404)
        return FakeResponse(200, json.dumps(REPLY))
    http = FakeHttp(route)
    counts = explain_day(cfg, DAY, http)
    assert len(http.calls) == 2 and http.calls[0][1]["time"] == T
    assert http.calls[0][1]["stationids"] == "1,2,3,4,5,6"
    lab = {(k, e, x): n for (k, e, x), n in counts.items()}
    for x in ("present", "qc_dropped", "other_level_sensor", "no_value", "not_in_frost_v1", "no_location"):
        assert lab[("hour01", "TA", x)] == 1, x
    assert lab[("day", "TAMRR", "not_checked")] == 1
    out = v3 / "compare/2026/12"
    rows = (out / "explain_20261212.csv").read_text().splitlines()
    assert "hour01;frost_Norway_TA_2026121212.txt;TA;METSN2:0;qc_dropped;air_temperature: qc 4" in rows
    assert "present: METSN1:0 TA (1)" in (out / "explain_20261212.txt").read_text()
