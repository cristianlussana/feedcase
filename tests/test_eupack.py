"""Zip files of the European streams: every reader finds packed files, merging never loses packed stations,
loose files are removed only when allowed and identical."""

import datetime as dt
import os
import time
import zipfile
from pathlib import Path

import pytest

from feedcase import eupack, storage
from feedcase.aggregate import aggregate_day, daily_rows
from feedcase.cli import main
from feedcase.config import ConfigError, load_config
from feedcase.cycle import Busy, Lock
from feedcase.monitor.store import count_stations, read_stations
from feedcase.monthly import aggregate_month
from feedcase.names import daily_path, hourly_path, monthly_path
from feedcase.stationfile import Row, read_station_file, update_station_file, write_station_file

CONFIG = Path(__file__).resolve().parents[1] / "config" / "case_v3_storeB.toml"
TODAY = dt.date(2026, 12, 31)
OLD = time.time() - 5 * 86400


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


def put(path, rows, mtime=OLD):
    write_station_file(path, [Row.from_values(s, 10, 50, 100, v) for s, v in rows])
    os.utime(path, (mtime, mtime))
    return path


def month(cfg, y=2025, m=11, prov="dwd"):
    """Hourly TA of two stations for a month and its neighbouring days."""
    t, end = dt.datetime(y, m, 1), dt.datetime(y + m // 12, m % 12 + 1, 1)
    files = []
    while t < end:
        files.append(put(hourly_path(cfg, prov, "TA", t), [("DWD1", t.hour), ("DWD2", t.day)]))
        t += dt.timedelta(hours=1)
    return files


def one(cfg, nation="germany", kind="hour01"):
    ps = eupack.periods(cfg, [nation], [kind])
    assert len(ps) == 1
    return ps[0]


def wipe(files):
    for f in files:
        f.unlink()


def test_pack_keeps_loose_and_is_identical(cfg):
    files = month(cfg)
    p = one(cfg)
    assert eupack.pack(cfg, p, TODAY, dry_run=True).status == "would pack" and not p.zip.exists()
    r = eupack.pack(cfg, p, TODAY)
    assert r.status == "packed" and r.files == len(files) == 720
    assert p.zip.name == "germany_hour01_202511.zip" and p.zip.parent.name == "2025"
    assert all(f.is_file() for f in files)
    with zipfile.ZipFile(p.zip) as z:
        for f in files:
            assert z.read(f.relative_to(p.base).as_posix()) == f.read_bytes()
    assert eupack.pack(cfg, p, TODAY).status == "up to date"
    assert eupack.check(p).problems == []
    assert not list(p.zip.parent.glob("*.part"))


def test_readers_find_packed_files(cfg):
    files = month(cfg)
    prod = next(x for x in cfg.daily_products("dwd", 6) if x.out == "TAMRR")
    day = dt.date(2025, 11, 10)
    before = daily_rows(cfg, prod, day)
    text = files[0].read_bytes()
    eupack.pack(cfg, one(cfg), TODAY)
    wipe(files)
    assert before and daily_rows(cfg, prod, day) == before
    assert storage.exists(files[0]) and storage.read_bytes(files[0]) == text
    assert count_stations(files[0]) == 2 and list(read_stations(files[0])["value"]) == [0, 1]
    gone = files[0].with_name("dwd_Germany_UU_2025110100.txt")
    assert not storage.exists(gone) and count_stations(gone) is None and read_stations(gone) is None
    with pytest.raises(FileNotFoundError):
        read_station_file(gone)
    assert storage.list_files(files[0].parent) == files[:24]


def test_download_of_a_packed_hour_keeps_its_stations(cfg):
    files = month(cfg)
    p = one(cfg)
    eupack.pack(cfg, p, TODAY)
    wipe(files)
    f = files[5]
    same = update_station_file(f, [Row.from_values("DWD1", 10, 50, 100, 5)])
    assert not same.written and not f.exists()                       # nothing new: stays packed only
    st = update_station_file(f, [Row.from_values("DWD1", 10, 50, 100, 9), Row.from_values("DWD3", 10, 50, 100, 1)])
    assert (st.kept, st.updated, st.added) == (1, 1, 1)
    want = {"DWD1": "9", "DWD2": "1", "DWD3": "1"}
    assert {r.sourceId: r.value for r in read_station_file(f)} == want
    assert eupack.pack(cfg, p, TODAY).status == "busy"               # just written
    assert eupack.pack(cfg, p, TODAY, force=True).files == 720       # packed members without a loose file stay
    f.unlink()
    assert {r.sourceId: r.value for r in read_station_file(f)} == want     # the replaced zip is read again


def test_same_size_change_is_packed_again(cfg):
    files = month(cfg)
    p = one(cfg)
    eupack.pack(cfg, p, TODAY)
    put(files[3], [("DWD1", 7), ("DWD2", 1)], time.time())           # 3 -> 7: same size, newer
    assert len(eupack.check(p).problems) == 1
    assert eupack.pack(cfg, p, TODAY, force=True).status == "packed"
    assert eupack.check(p).problems == []


def test_closed_periods(cfg):
    base = Path("/x")
    h = eupack.Period("uk", "hour01", 2026, 12, base)
    d = eupack.Period("uk", "day", 2026, None, base)
    assert not eupack.is_closed(cfg, h, dt.date(2027, 1, 9)) and eupack.is_closed(cfg, h, dt.date(2027, 1, 10))
    assert not eupack.is_closed(cfg, d, dt.date(2027, 2, 9)) and eupack.is_closed(cfg, d, dt.date(2027, 2, 10))


def test_daily_year_and_monthly_files(cfg):
    files = [put(daily_path(cfg, "ea", "RR", dt.date(2025, 3, k), "06to06"), [("EA1", 1.5)]) for k in range(1, 32)]
    p = one(cfg, "uk", "day")
    assert eupack.pack(cfg, p, TODAY).files == 31 and p.zip == p.base / "uk_day_2025.zip"
    wipe(files)
    aggregate_month(cfg, dt.date(2025, 3, 1))
    assert read_station_file(monthly_path(cfg, "ea", "RR", dt.date(2025, 3, 1), "06to06"))[0].value == "46.5"
    assert eupack.periods(cfg, ["uk"], ["month"]) == []


def test_failed_check_leaves_no_zip(cfg, monkeypatch):
    month(cfg)
    p = one(cfg)
    real = zipfile.ZipFile.read
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda self, n, *a: real(self, n, *a) + b"x")
    with pytest.raises(OSError):
        eupack.pack(cfg, p, TODAY)
    assert not p.zip.exists() and not list(p.zip.parent.glob("*.part"))


def test_remove_needs_permission_lock_and_same_bytes(cfg):
    files = month(cfg)
    p = one(cfg)
    eupack.pack(cfg, p, TODAY)
    with pytest.raises(ConfigError):
        eupack.remove_loose(cfg, p, TODAY)
    assert all(f.exists() for f in files)
    cfg.sections["eu_pack"]["allow_remove"] = True
    with Lock(cfg, "eu", 75), pytest.raises(Busy):
        eupack.remove_loose(cfg, p, TODAY)
    put(files[3], [("DWD1", 7), ("DWD2", 1)])
    r = eupack.remove_loose(cfg, p, TODAY)
    assert r.files == 719 and [f for f in files if f.exists()] == [files[3]]
    assert not files[-1].parent.exists() and files[3].parent.exists()
    assert eupack.unpack(p).files == 719 and all(f.exists() for f in files)
    assert read_station_file(files[3])[0].value == "7"               # the newer loose file is not replaced
    assert eupack.lock_group(cfg, "italy") == "it" and eupack.lock_group(cfg, "uk") == "eu"


def test_only_europe_is_packed(cfg):
    f = put(hourly_path(cfg, "frost", "TA", dt.datetime(2025, 11, 1)), [("SN1", 1)])
    assert eupack.periods(cfg) == [] and storage._locate(f.parent) is None


def test_command(cfg, capsys, tmp_path):
    files = month(cfg)
    args = ["eu-pack", "--config", str(CONFIG), "--path", f"root={tmp_path}/case_real_v3", "--today", "2026-12-31"]
    assert main(args + ["--dry-run"]) == 0
    assert "germany hour01 2025-11: would pack, 720 files" in capsys.readouterr().out
    assert main(args) == 0 and main(args + ["--check"]) == 0
    assert main(args + ["--remove-loose"]) == 2 and all(f.exists() for f in files)
    assert main(args + ["--nation", "norway"]) == 2
