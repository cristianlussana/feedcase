"""Monthly files from daily files: functions, completeness, names, -1, cycle, CLI."""

import datetime as dt
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.cycle import Cycle
from feedcase.monthly import aggregate_month, fun_of
from feedcase.names import daily_path, monthly_path
from feedcase.stationfile import Row, read_station_file, write_station_file

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
NOV = [dt.date(2026, 11, d) for d in range(1, 31)]


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


def put(cfg, prov, el, day, rows, window=None):
    write_station_file(daily_path(cfg, prov, el, day, window),
                       [Row.from_values(s, 10.0, 60.0, 100, v) for s, v in rows])


def values(path):
    return {r.sourceId: r.value for r in read_station_file(path)}


def test_fun_of():
    assert [fun_of(x) for x in ("RR", "RR010", "TAM", "TAMRR010", "TAX", "TAXRR", "TAN010", "UU")] == \
        ["sum", "sum", "mean", "mean", "max", "max", "min", None]


def test_month_rules(cfg):
    for i, d in enumerate(NOV):
        put(cfg, "frost", "RR", d, [("METSN1:0", 1.0 if i else -1), ("METSN2:0", 2.0)][: 2 if i < 29 else 1])
        put(cfg, "frost", "TAM", d, [("METSN1:0", i), ("METSN2:0", 1.25)][: 2 if i < 27 else 1])
        put(cfg, "frost", "TAX", d, [("METSN1:0", i)], window="18to18")
        put(cfg, "fmi", "TAN", d, [("FMI1:fmi", -i)])
    res = aggregate_month(cfg, dt.date(2026, 11, 17))
    m = dt.date(2026, 11, 1)
    # RR: SN1 every day (day 1 = -1 -> 0): 29.0; SN2 missing 1 day -> no value
    assert values(monthly_path(cfg, "frost", "RR", m)) == {"METSN1:0": "29"}
    # TAM: SN1 mean of 0..29 = 14.5; SN2 27 of 30 days (= 90 %) -> 1.25 -> 1.3 (half up)
    assert values(monthly_path(cfg, "frost", "TAM", m)) == {"METSN1:0": "14.5", "METSN2:0": "1.3"}
    assert values(monthly_path(cfg, "frost", "TAX", m, "18to18")) == {"METSN1:0": "29"}
    assert monthly_path(cfg, "frost", "TAX", m, "18to18").name == "frost_Norway_TAX_18to18_202611.txt"
    assert values(monthly_path(cfg, "fmi", "TAN", m)) == {"FMI1:fmi": "-29"}
    assert monthly_path(cfg, "fmi", "TAN", m).parent.name == "2026"
    assert {(r.provider, r.element, r.window, r.stations) for r in res} >= {("frost", "RR", None, 1)}


def test_too_few_days_no_file(cfg):
    for d in NOV[:26]:                      # 26 of 30 days < 90 %
        put(cfg, "smhi", "TAM", d, [("SMHI1", 1.0)])
    res = aggregate_month(cfg, dt.date(2026, 11, 1))
    assert res[0].stations == 0 and not monthly_path(cfg, "smhi", "TAM", dt.date(2026, 11, 1)).exists()


def test_monthly_cycle_previous_and_current(cfg):
    for d in NOV:
        put(cfg, "frost", "RR", d, [("METSN1:0", 1.0)])
    c = Cycle(cfg, "monthly", dt.datetime(2026, 12, 1, 1, 30))
    assert c.run() == 0
    assert [r[1] for r in c.results] == ["2026-11", "2026-12"]
    assert values(monthly_path(cfg, "frost", "RR", dt.date(2026, 11, 1))) == {"METSN1:0": "30"}


def test_cli_monthly(cfg, capsys, tmp_path):
    from feedcase.cli import main
    for d in NOV:
        put(cfg, "frost", "TAM", d, [("METSN1:0", 2.0)])
    rc = main(["monthly", "--config", str(CONFIG), "--path", f"root={tmp_path}/case_real_v3",
               "--from", "2026-11"])
    assert rc == 0 and "2026-11 frost TAM: 1 stations (written)" in capsys.readouterr().out


def test_cli_one_provider(cfg, capsys, tmp_path):
    """--provider: the other providers' files are neither read nor written."""
    from feedcase.cli import main
    for d in NOV:
        put(cfg, "frost", "TAM", d, [("METSN1:0", 2.0)])
        put(cfg, "imgw", "TAM", d, [("IMGW249180010", 3.0)])
    args = ["monthly", "--config", str(CONFIG), "--path", f"root={tmp_path}/case_real_v3", "--from", "2026-11"]
    assert main([*args, "--provider", "imgw"]) == 0
    out, m = capsys.readouterr().out, dt.date(2026, 11, 1)
    assert "imgw" in out and "frost" not in out
    assert values(monthly_path(cfg, "imgw", "TAM", m)) == {"IMGW249180010": "3"}
    assert not monthly_path(cfg, "frost", "TAM", m).exists()
    assert main([*args, "--provider", "xx"]) == 2
