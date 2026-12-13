"""feedcase compare: counts, reasons for missing stations, value differences, outputs."""

import csv
import datetime as dt
from pathlib import Path

import pytest

from feedcase.compare import compare_day, reason_missing
from feedcase.config import load_config
from feedcase.stationfile import Row, write_station_file

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
DAY = dt.date(2026, 12, 12)


@pytest.fixture
def setup(tmp_path):
    cfg = load_config(CONFIG)
    cfg.override_paths([f"root={tmp_path}/case_real_v3"])
    v2 = tmp_path / "case_real_v2"
    cfg.sections["compare"]["v2_root"] = str(v2)
    return cfg, v2, Path(cfg.paths["root"])


def put(root, kind, name, rows):
    write_station_file(root / "raw" / kind / "2026/12/12" / name,
                       [Row.from_values(s, lon, lat, z, v) for s, lon, lat, z, v in rows])


def test_reasons():
    assert reason_missing("frost", "METSN246900:0", set()) == "sefi_in_frost"
    assert reason_missing("frost", "METSN21680:0", {21680}) == "known_frost"
    assert reason_missing("frost", "METSN18700:0", {21680}) == "unknown"
    assert reason_missing("fmi", "FMI100971:fmi", set()) == "unknown"
    per = {"TA_010": [8135], "all": [16040]}
    assert reason_missing("frost", "METSN8135:0", per, "TA_010") == "known_frost"
    assert reason_missing("frost", "METSN8135:0", per, "TA") == "unknown"
    assert reason_missing("frost", "METSN16040:0", per, "UU") == "known_frost"


def test_compare_day(setup):
    cfg, v2, v3 = setup
    ta = "frost_Norway_TA_2026121212.txt"
    put(v2, "hour01", ta, [("METSN18700:0", 10.72, 59.9423, 94, 1.0),          # same
                           ("METSN46432:0", 6.71, 59.83, 1370, -14.6),         # value differs
                           ("METSN246900:0", 17.1, 60.1, 20, 2.0),             # SE in Frost file
                           ("METSN21680:0", 10.03, 60.93, 542, -3.0),          # known
                           ("METSN99999:0", 10.0, 60.0, 5, 0.0)])              # unknown
    put(v3, "hour01", ta, [("METSN18700:0", 10.72, 59.9423, 94, 1.0),
                           ("METSN46432:0", 6.71, 59.83, 1370, -4.6),
                           ("METSN3370:0", 11.0, 59.0, 50, -1.8)])            # only v3
    put(v2, "hour01", "frost_Norway_UU_2026121212.txt", [("METSN18700:0", 10.72, 59.9423, 94, 80)])
    put(v3, "hour01", "frost_Norway_TAX_1_2026121212.txt", [("METSN18700:0", 10.72, 59.9423, 94, 2)])
    put(v2, "day", "fmi_Finland_TAM_20261212.txt", [("FMI1:fmi", 25.0, 60.0, None, -1.0)])
    put(v3, "day", "fmi_Finland_TAM_20261212.txt", [("FMI1:fmi", 25.0, 60.0, 17, -1.0)])
    s = compare_day(cfg, DAY)
    t = s[("frost", "hour01", "TA")]
    assert (t["both"], t["only_v2"], t["only_v3"], t["val_diff"], t["max_abs_diff_x1000"]) == (2, 3, 1, 1, 10000)
    assert (t["missing:sefi_in_frost"], t["missing:known_frost"], t["missing:unknown"]) == (1, 1, 1)
    assert s[("frost", "hour01", "UU")]["missing:file_missing_v3"] == 1
    assert s[("frost", "hour01", "TAX_1")]["files_only_v3"] == 1
    assert s[("fmi", "day", "TAM")]["meta_diff"] == 1 and s[("fmi", "day", "TAM")]["val_diff"] == 0
    out = v3 / "compare/2026/12"
    miss = list(csv.reader(open(out / "missing_20261212.csv"), delimiter=";"))
    assert ["hour01", ta, "frost", "TA", "METSN99999:0", "unknown"] in miss
    vals = list(csv.reader(open(out / "values_20261212.csv"), delimiter=";"))
    assert vals[1] == ["hour01", ta, "frost", "TA", "METSN46432:0", "-14.6", "-4.6", "10.000"]
    txt = (out / "compare_20261212.txt").read_text()
    assert "frost    hour01 TA" in txt and "1/1/0/1" in txt


def test_refuses_output_inside_case_v2(setup):
    cfg, v2, v3 = setup
    cfg.sections["compare"]["out"] = str(v2 / "compare")
    with pytest.raises(ValueError, match="inside CASE v2"):
        compare_day(cfg, DAY)


def test_cli_compare(setup, capsys):
    from feedcase.cli import main
    cfg, v2, v3 = setup
    put(v2, "day", "fmi_Finland_RR_20261212.txt", [("FMI1:fmi", 25.0, 60.0, 17, 1.0)])
    put(v3, "day", "fmi_Finland_RR_20261212.txt", [("FMI1:fmi", 25.0, 60.0, 17, 1.0)])
    rc = main(["compare", "--config", str(CONFIG), "--path", f"root={v3}", "--v2-root", str(v2),
               "--from", "2026-12-12"])
    assert rc == 0 and "fmi      day    RR" in capsys.readouterr().out


def test_only_case_v3_providers_plain_newlines_bad_file(setup):
    cfg, v2, v3 = setup
    put(v2, "day", "ecad_Norway_RR_20261212.txt", [("ECA1:ecad", 10.0, 60.0, 5, 1.0)])
    bad = v2 / "raw/day/2026/12/12/frost_Norway_RR_20261212.txt"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"\xff\xfe not a station file\n1;2\n")
    s = compare_day(cfg, DAY)
    assert not any(k[0] == "ecad_Norway" or k[0] == "ecad" for k in s)
    raw = (v3 / "compare/2026/12/missing_20261212.csv").read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")


def test_known_missing_per_element(setup):
    cfg, v2, v3 = setup
    cfg.sections["compare"]["known_missing"] = {"TA_010": [8135]}
    for el in ("TA", "TA_010"):
        put(v2, "hour01", f"frost_Norway_{el}_2026121212.txt", [("METSN8135:0", 10.0, 60.0, 5, 1.0)])
        put(v3, "hour01", f"frost_Norway_{el}_2026121212.txt", [("METSN18700:0", 10.72, 59.9423, 94, 1.0)])
    s = compare_day(cfg, DAY)
    assert s[("frost", "hour01", "TA_010")]["missing:known_frost"] == 1
    assert s[("frost", "hour01", "TA")]["missing:unknown"] == 1
