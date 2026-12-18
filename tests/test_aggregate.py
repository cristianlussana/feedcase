import datetime as dt
from pathlib import Path

import pytest

from feedcase.aggregate import (aggregate_values, daily_rows, fill_the_gaps, r_round3,
                                window_hours)
from feedcase.cli import main
from feedcase.config import ConfigError, DailyProduct, load_config
from feedcase.names import hourly_path
from feedcase.stationfile import HEADER, Row, read_station_file, write_station_file

REPO = Path(__file__).resolve().parents[1]
D = dt.date(2026, 12, 1)


def test_window_hours():
    h = window_hours(D, 6)
    assert (h[0], h[-1], len(h)) == (dt.datetime(2026, 11, 30, 7), dt.datetime(2026, 12, 1, 6), 24)
    h = window_hours(D, 18)
    assert (h[0], h[-1]) == (dt.datetime(2026, 11, 30, 19), dt.datetime(2026, 12, 1, 18))
    h = window_hours(D, 0)                      # 00to00: D 01 ... D+1 00, labelled D
    assert (h[0], h[-1]) == (dt.datetime(2026, 12, 1, 1), dt.datetime(2026, 12, 2, 0))


def test_fill_the_gaps():
    assert fill_the_gaps([1.0, None, 3.0]) == [1.0, 2.0, 3.0]
    assert fill_the_gaps([1.0, None, None, 4.0]) == [1.0, None, None, 4.0]   # 2 in a row: no
    assert fill_the_gaps([None, 2.0, None]) == [None, 2.0, None]             # ends: never
    assert fill_the_gaps([1.0, None, 3.0, None, 5.0]) == [1.0, 2.0, 3.0, 4.0, 5.0]
    x = [1.0, 2.0, 3.0]
    assert fill_the_gaps(x) == x and fill_the_gaps(x) is not x


def test_aggregate_values_threshold():
    x = [1.0] * 22 + [None, None]
    assert aggregate_values(x, "sum", 0.9) == 22.0          # 22 of 24 valid: sum of the 22
    assert aggregate_values([1.0] * 21 + [None] * 3, "sum", 0.9) is None
    assert aggregate_values([None] * 24, "max", 0.9) is None
    v = [float(k) for k in range(24)]
    assert aggregate_values(v, "mean", 0.9) == 11.5
    assert aggregate_values(v, "max", 0.9) == 23.0
    assert aggregate_values(v, "min", 0.9) == 0.0
    with pytest.raises(ValueError):
        aggregate_values(v, "median", 0.9)


def test_r_round3():
    assert r_round3(7.591666666666667) == 7.592
    assert r_round3(9.3166666) == 9.317
    assert r_round3(-0.0004) == -0.0
    assert r_round3(2.0) == 2.0
    assert r_round3(-13.25) == -13.25


def make_cfg(tmp_path, extra=""):
    root = tmp_path / "case_real_v3"
    text = (REPO / "config" / "case_v3_storeB.toml").read_text()
    text = text.replace("/lustre/storeB/project/metkl/senorge2/case/case_real_v3", str(root))
    p = tmp_path / "cfg.toml"
    p.write_text(text + extra)
    return load_config(p), p


def put_hour(cfg, provider, code, when, rows):
    write_station_file(hourly_path(cfg, provider, code, when), rows)


def test_shipped_daily_products():
    cfg = load_config(REPO / "config" / "case_v3_storeB.toml")
    assert len(cfg.daily_products("frost")) == 14
    assert len(cfg.daily_products("fmi")) == 7 and len(cfg.daily_products("smhi")) == 7
    assert DailyProduct("frost", "RR_010", "sum", 6, "RR010", 0.9) in cfg.daily
    assert [p.out for p in cfg.daily_products("smhi", 0)] == ["TAM"]


def test_daily_rows(tmp_path):
    cfg, _ = make_cfg(tmp_path)
    prod = DailyProduct("frost", "TA", "mean", 6, "TAMRR", 0.9)
    hours = window_hours(D, 6)
    for k, when in enumerate(hours):
        rows = [Row.from_values("METSN1:0", 10.72, 59.9423, 94, 1.0 + k)]       # always there
        if k not in (3, 10, 20):                                                   # 3 single gaps
            rows.append(Row.from_values("METSN2:0", 5.0, 60.0, 10, 2.0))
        if k >= 5:                                                                 # appears late
            rows.append(Row.from_values("METSN3:0", 7.0 + k, 61.0, None, 3.0))     # coords move
        if k == 12:
            continue                                                               # missing file
        put_hour(cfg, "frost", "TA", when, rows)
    out = daily_rows(cfg, prod, D)
    ids = [r.sourceId for r in out]
    assert ids == ["METSN1:0", "METSN2:0"]       # METSN3 has only 18 values -> not written
    # METSN1: hour 12 missing, filled with the mean of 11 and 13 -> 24 values, mean 12.5
    assert out[0].line() == "METSN1:0;10.72;59.9423;94;12.5"
    # METSN2: gaps at 3, 10, 20 filled, hour 12 (missing file) filled too -> 2
    assert out[1].value == "2"


def test_rr_minus_one_and_coordinates_from_first_file(tmp_path):
    cfg, _ = make_cfg(tmp_path)
    prod = DailyProduct("fmi", "RR_1", "sum", 6, "RR", 0.9)
    for k, when in enumerate(window_hours(D, 6)):
        put_hour(cfg, "fmi", "RR_1", when,
                 [Row.from_values("FMI1:fmi", 25.5 + (k > 0), 60.3, None, -1 if k % 2 else 0.25)])
    out = daily_rows(cfg, prod, D)
    assert out[0].line() == "FMI1:fmi;25.5;60.3;NA;3"      # -1 -> 0; 12 x 0.25; first lon


def test_per_station_is_default_and_superset(tmp_path):
    cfg, _ = make_cfg(tmp_path)
    prod = DailyProduct("fmi", "TA", "max", 18, "TAX", 0.9)
    _write_window(cfg, "fmi", "TA", 18, {"A": [1.0] * 24, "B": [2.0] * 23 + [None],
                                         "C": [3.0] * 10 + [None] * 14})
    assert cfg.frac_rule == "per_station"
    per = {r.sourceId: r.line() for r in daily_rows(cfg, prod, D)}
    cfg.frac_rule = "casev2"
    v2 = {r.sourceId: r.line() for r in daily_rows(cfg, prod, D)}
    assert set(v2) == {"A"} and set(per) == {"A", "B"}
    assert all(per[k] == v2[k] for k in v2)        # same lines for every CASE v2 station


def test_aggregate_cli_writes_case_v2_names(tmp_path, capsys):
    cfg, p = make_cfg(tmp_path)
    for when in window_hours(D, 18):
        put_hour(cfg, "smhi", "TA", when, [Row.from_values("SMHI98230", 18.05, 59.34, 43.1, -2.25)])
    assert main(["aggregate", "--config", str(p), "--from", "2026-12-01",
                 "--provider", "smhi", "--window", "18"]) == 0
    f = tmp_path / "case_real_v3/raw/day/2026/12/01/smhi_Sweden_TAX_18to18_20261201.txt"
    assert f.read_text() == HEADER + "\nSMHI98230;18.05;59.34;43.1;-2.25\n"
    assert read_station_file(f.with_name("smhi_Sweden_TAN_18to18_20261201.txt"))[0].value == "-2.25"
    assert "no station with enough data" not in capsys.readouterr().out
    # path override: read hourly files from elsewhere, nothing found -> no file, exit 0
    other = tmp_path / "other"
    assert main(["aggregate", "--config", str(p), "--from", "2026-12-01", "--provider", "fmi",
                 "--path", f"hour01={other}/%Y/%m/%d"]) == 0
    assert "no station with enough data" in capsys.readouterr().out


def test_daily_config_errors(tmp_path):
    base = (REPO / "config" / "case_v3_storeB.toml").read_text().split("\n[aggregate]")[0]
    p = tmp_path / "c.toml"
    for entry, msg in [('provider = "xyz", input = "TA", fun = "mean", end_hour = 6, out = "X"', "unknown provider"),
                       ('provider = "fmi", input = "TA", fun = "median", end_hour = 6, out = "X"', "fun"),
                       ('provider = "fmi", input = "TA", fun = "mean", end_hour = 24, out = "X"', "end_hour"),
                       ('provider = "fmi", input = "TA", fun = "mean", out = "X"', "lacks")]:
        p.write_text(base + "\n[aggregate]\ndaily = [{ " + entry + " }]\n")
        with pytest.raises(ConfigError, match=msg):
            load_config(p)
    dup = '{ provider = "fmi", input = "TA", fun = "mean", end_hour = 6, out = "X" }'
    p.write_text(base + f"\n[aggregate]\ndaily = [{dup}, {dup}]\n")
    with pytest.raises(ConfigError, match="same file"):
        load_config(p)


def test_r_mean_and_round_match_r():
    # FMI102033, TA 2026-11-30T07 ... 2026-12-01T06 (CASE v2 TAMRR_06to06 = -5.662)
    v = [-7.9, -7.9, -6.6, -6.2, -6.1, -5.5, -5.8, -5.4, -5.9, -5.8, -5.8, -5.6, -5.7, -5.6,
         -5.6, -5.3, -5.4, -5.6, -5.2, -5.0, -4.7, -4.6, -4.5, -4.2]
    from feedcase.aggregate import r_mean, r_round, r_sum
    assert r_round(r_mean(v), 3) == -5.662          # a plain float mean would give -5.663
    assert r_sum([1.5, 2.25, -0.75]) == 3.0
    assert r_round(0.125, 2) == 0.12 and r_round(0.135, 2) == 0.14   # ties to even digit


def _write_window(cfg, provider, code, end_hour, stations):
    """stations: {sid: list of 24 values or None (station missing that hour)}"""
    for k, when in enumerate(window_hours(D, end_hour)):
        rows = [Row.from_values(sid, 10.0, 60.0, 5, x[k]) for sid, x in stations.items()
                if x[k] is not None]
        put_hour(cfg, provider, code, when, rows)


def test_frac_rule_casev2_quirk(tmp_path):
    cfg, _ = make_cfg(tmp_path)
    prod = DailyProduct("frost", "RR_1", "sum", 6, "RR", 0.9)
    full = [0.5] * 24
    end_gap = [0.5] * 23 + [None]                  # 23 values, gap at the edge: not fillable
    poor = [0.5] * 10 + [None] * 14                # 10 values: fails the 90 % test
    cfg.frac_rule = "casev2"
    _write_window(cfg, "frost", "RR_1", 6, {"A": full, "B": end_gap})
    ids = {r.sourceId: r.value for r in daily_rows(cfg, prod, D)}
    assert ids == {"A": "12", "B": "11.5"}         # nobody fails -> B = sum of its 23 values
    (tmp_path / "x").mkdir()
    cfg2, _ = make_cfg(tmp_path / "x")
    cfg2.frac_rule = "casev2"
    _write_window(cfg2, "frost", "RR_1", 6, {"A": full, "B": end_gap, "C": poor})
    ids = {r.sourceId: r.value for r in daily_rows(cfg2, prod, D)}
    assert ids == {"A": "12"}                      # C fails -> B is dropped too (CASE v2)
    cfg2.frac_rule = "per_station"
    ids = {r.sourceId: r.value for r in daily_rows(cfg2, prod, D)}
    assert ids == {"A": "12", "B": "11.5"}         # intended rule


def test_frac_rule_config(tmp_path):
    cfg, p = make_cfg(tmp_path)
    assert cfg.frac_rule == "per_station"
    p.write_text(p.read_text().replace('frac_rule = "per_station"', 'frac_rule = "strict"'))
    with pytest.raises(ConfigError, match="frac_rule"):
        load_config(p)
