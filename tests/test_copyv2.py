"""Copy CASE v2 into CASE v3: only missing files, only frost/fmi/smhi, never into CASE v2."""

import datetime as dt
from pathlib import Path

import pytest

from feedcase.config import ConfigError, load_config
from feedcase.copyv2 import copy_v2

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
D = dt.date(1990, 1, 1)


@pytest.fixture
def setup(tmp_path):
    cfg = load_config(CONFIG)
    cfg.override_paths([f"root={tmp_path}/case_real_v3"])
    v2 = tmp_path / "case_real_v2"
    cfg.sections["compare"]["v2_root"] = str(v2)
    day = v2 / "raw/day/1990/01/01"
    day.mkdir(parents=True)
    for n in ("frost_Norway_RR_19900101.txt", "fmi_Finland_TAM_19900101.txt", "ecad_Norway_TG_19900101.txt",
              "seNorge2018v2309_RR_19900101.txt", "frost_Norway_TAX_19900101.txt"):
        (day / n).write_text(f"sourceId;lon;lat;z;value\n{n}\n")
    hour = v2 / "raw/hour01/1990/01/01"
    hour.mkdir(parents=True)
    (hour / "frost_Norway_TA_1990010112.txt").write_text("sourceId;lon;lat;z;value\nMETSN1:0;1;1;1;1\n")
    return cfg, v2


def test_copy_only_missing(setup):
    cfg, v2 = setup
    mine = cfg.folder("day", D) / "frost_Norway_TAX_19900101.txt"
    mine.parent.mkdir(parents=True)
    mine.write_text("CASE v3\n")
    dry = copy_v2(cfg, D, D, dry_run=True)
    assert dry["total"] == {"copied": 3, "in CASE v3 already": 1, "not copied (other file)": 2}
    assert not (cfg.folder("day", D) / "frost_Norway_RR_19900101.txt").exists()
    s = copy_v2(cfg, D, D)
    assert s["total"]["copied"] == 3
    assert mine.read_text() == "CASE v3\n"                                   # never replaced
    assert (cfg.folder("day", D) / "fmi_Finland_TAM_19900101.txt").read_text().endswith("fmi_Finland_TAM_19900101.txt\n")
    assert not (cfg.folder("day", D) / "ecad_Norway_TG_19900101.txt").exists()
    assert (cfg.folder("hour01", D) / "frost_Norway_TA_1990010112.txt").exists()
    run = next((Path(cfg.paths["root"]) / "copyv2").iterdir())
    listed = (run / "copied_1990.txt").read_text().split()
    assert "day/1990/01/01/frost_Norway_RR_19900101.txt" in listed and len(listed) == 3
    assert copy_v2(cfg, D, D)["total"].get("copied", 0) == 0                  # second run: nothing
    # mtime kept
    src = v2 / "raw/day/1990/01/01/fmi_Finland_TAM_19900101.txt"
    assert int(src.stat().st_mtime) == int((cfg.folder("day", D) / src.name).stat().st_mtime)


def test_providers_and_kinds(setup):
    cfg, _ = setup
    s = copy_v2(cfg, D, D, providers=["fmi"], kinds=("day",))
    assert s["total"]["copied"] == 1


def test_never_into_case_v2(setup, tmp_path):
    cfg, v2 = setup
    cfg.override_paths([f"root={v2}/raw/v3"])
    with pytest.raises(ConfigError):
        copy_v2(cfg, D, D)


def test_failed_copy_is_skipped_not_fatal(setup, monkeypatch):
    cfg, _ = setup
    from feedcase import copyv2
    real = copyv2._copy_checked
    monkeypatch.setattr(copyv2, "_copy_checked",
                        lambda src, dst, tries=2: False if "RR" in src.name else real(src, dst, tries))
    s = copy_v2(cfg, D, D)
    assert s["total"]["failed"] == 1 and s["total"]["copied"] == 3      # TAM, TAX, hourly TA
    run = next((Path(cfg.paths["root"]) / "copyv2").iterdir())
    assert "frost_Norway_RR_19900101.txt" in (run / "failed.txt").read_text()
    assert not list(cfg.folder("day", D).glob("*.part"))


def test_copy_checked_bytes(tmp_path):
    from feedcase.copyv2 import _copy_checked
    src = tmp_path / "a.txt"
    src.write_bytes(b"x" * 6407)
    assert _copy_checked(src, tmp_path / "b.txt") and (tmp_path / "b.txt").read_bytes() == b"x" * 6407
