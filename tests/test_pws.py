"""PWS stream: rules of docs/pws.md on small fake MET Nordic station files."""

import datetime as dt
import math
from pathlib import Path

import numpy as np
import pytest

from feedcase.config import load_config
from feedcase.pws import Pws, fill_single_gaps, station_key, theil_sen
from feedcase.stationfile import read_station_file

ROOT = Path(__file__).resolve().parents[1]
D = dt.date(2026, 12, 26)


def test_theil_sen_and_key():
    assert theil_sen([0, 1, 3], [0, 1, 3], 2) == pytest.approx(2)
    assert theil_sen([0, 1, 3, 4], [0, 1, 30, 4], 2) == pytest.approx(2)    # spike-resistant
    k = station_key(5_912_345, 1_073_456, 3)
    assert k == 149123451907345603


def test_fill_single_gaps():
    h = np.arange(6, dtype=float)
    M = np.array([[1, 2, np.nan, 4, 5, 6],          # single gap -> 3
                  [1, np.nan, np.nan, 4, 5, 6],     # two in a row -> not filled
                  [0, 0, np.nan, 0, 0, 0]], float)
    F, f = fill_single_gaps(h, M, 0, 6, precip=False)
    assert F[0, 2] == pytest.approx(3) and f[0, 2]
    assert np.isnan(F[1, 1]) and np.isnan(F[1, 2])
    Fp, _ = fill_single_gaps(h, M, 0, 6, precip=True)
    assert Fp[2, 2] == 0
    E = np.array([[np.nan, 2, 3, 4, 5, 6]], float)   # first hour, nothing before -> extrapolate
    F, f = fill_single_gaps(h, E, 0, 6, precip=False)
    assert F[0, 0] == pytest.approx(1)
    N = np.array([[-5, np.nan, 0.0, 0.1, 0.2, 0.3]], float)
    F, _ = fill_single_gaps(h, N, 0, 6, precip=True)
    assert F[0, 1] >= 0


def write_hour(base, var, t, rows):
    p = base / f"{t:%Y/%m/%d}" / f"obs_{var}_{t:%Y%m%dT%HZ}.txt"
    p.parent.mkdir(parents=True, exist_ok=True)
    head = "lat;lon;elev;value;prid;dqc" + (";raw;qq1;windg" if var == "rr1" else "")
    tail = ";0;0;0" if var == "rr1" else ""
    p.write_text(head + "\n" + "".join(f"{la};{lo};{el};{v};{pr};{q}{tail}\n" for la, lo, el, v, pr, q in rows))


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config" / "case_v3_storeB.toml")
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    base = tmp_path / "yr"
    c.sections["pws"]["ta"] = [str(base) + "/%Y/%m/%d/obs_ta_%Y%m%dT%HZ.txt"]
    c.sections["pws"]["rr"] = [str(base) + "/%Y/%m/%d/obs_rr1_%Y%m%dT%HZ.txt"]
    c.base = base
    return c


def test_daily_files(cfg):
    base = cfg.base
    t = dt.datetime(2026, 12, 25, 0)
    while t <= dt.datetime(2026, 12, 27, 6):
        h = t.hour
        ta = [(60.12345, 10.54321, 100, 1.0 + (h % 24) / 10, 3, 0),        # complete netatmo
              (60.2, 10.6, 50, 5.0, 1, 0),                                   # WMO: left out
              (60.3, 10.7, 50, 9.0, 3, 5)]                                   # dqc != 0: left out
        if not (t.day == 26 and h == 12):                                    # one hour missing -> filled
            ta.append((61.0, 11.0, 200, 2.0, 9, 0))
        if not (t.day == 26 and h in (12, 13)):                              # two hours missing -> out
            ta.append((62.0, 12.0, 300, 3.0, 3, 0))
        # Cordulus jitter within 50 m (same elevation) -> one station
        ta.append((63.0 + 0.0001 * (h % 3), 13.0, 10, 4.0, 10, 0))
        # elevation changes inside the day -> out
        ta.append((64.0, 14.0, 10 if h < 12 else 11, 4.0, 3, 0))
        # same position twice in one file at 10 UTC -> that hour out, filled
        if h == 10:
            ta += [(65.0, 15.0, 5, 1.0, 3, 0), (65.0, 15.0, 5, 9.0, 3, 0)]
        else:
            ta.append((65.0, 15.0, 5, 1.0, 3, 0))
        if not (t.day == 26 and h == 15):          # whole file missing at 15 UTC on 26 Dec
            write_hour(base, "ta", t, ta)
        write_hour(base, "rr1", t, [(60.12345, 10.54321, 100, 0.5, 3, 0),
                                     (66.0, 16.0, "NA", 0.1, 3, 0)])
        t += dt.timedelta(hours=1)
    p = Pws(cfg)
    res = p.daily(D, D)
    root = Path(cfg.paths["root"])
    def rows(name):
        return {r.sourceId: r for r in read_station_file(root / f"raw/day/2026/12/26/pws_Nordic_{name}_20261226.txt")}
    tam = rows("TAM_00to00")
    ids = {s.split(":")[1] for s in tam}
    assert ids <= {"3", "9", "10"}
    k = f"PWS{station_key(6012345, 1054321, 3)}:3"
    assert k in tam and tam[k].z == "100" and tam[k].lon == "10.54321"
    assert f"PWS{station_key(6100000, 1100000, 9)}:9" in tam            # 1-h gap filled
    assert f"PWS{station_key(6200000, 1200000, 3)}:3" not in tam        # 2-h gap
    assert f"PWS{station_key(6400000, 1400000, 3)}:3" not in tam        # elevation change
    assert f"PWS{station_key(6500000, 1500000, 3)}:3" in tam            # duplicate hour filled
    cord = [s for s in tam if s.endswith(":10")]
    assert len(cord) == 1
    # RR: 0.5 mm every hour -> 12 mm; NA elevation stays NA without DEM
    rr = rows("RR_06to06")
    assert float(rr[k].value) == pytest.approx(12.0)
    assert rr[f"PWS{station_key(6600000, 1600000, 3)}:3"].z == "NA"
    tax = rows("TAX_18to18")
    assert float(tax[k].value) == pytest.approx(3.3)   # hour 23 of 25 Dec: 1 + 23/10
    for name in ("TAMRR_06to06", "TAXRR_06to06", "TANRR_06to06", "TAN_18to18"):
        assert (root / f"raw/day/2026/12/26/pws_Nordic_{name}_20261226.txt").is_file()


def test_too_few_files(cfg):
    base = cfg.base
    for h in range(10):                       # 10 of 24 files -> no file (< 70 %)
        write_hour(base, "ta", dt.datetime(2026, 12, 26, h + 1), [(60.0, 10.0, 1, 1.0, 3, 0)])
    assert Pws(cfg).day_rows("ta", 0, D) is None
