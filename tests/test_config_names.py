import datetime as dt
import os
import tempfile
from pathlib import Path

import pytest

from feedcase.cli import main
from feedcase.config import ConfigError, load_config
from feedcase.names import (daily_name, daily_path, hourly_name, hourly_path, monthly_name,
                            monthly_path, window_label)

REPO = Path(__file__).resolve().parents[1]

TOML = """
[paths]
root = "{root}"
hour01 = "{{root}}/raw/hour01/%Y/%m/%d"
day = "{{root}}/raw/day/%Y/%m/%d"
month = "{{root}}/raw/month/%Y"
meta = "{{root}}/meta"
run = "{{root}}/run"
tmp = "{{root}}/run/tmp"
log = "{{root}}/log/%Y/%m"

[providers]
frost = "frost_Norway"
fmi = "fmi_Finland"
smhi = "smhi_Sweden"
"""


def write_cfg(tmp_path, root):
    p = tmp_path / "cfg.toml"
    p.write_text(TOML.format(root=root))
    return p


def test_shipped_config_is_valid():
    cfg = load_config(REPO / "config" / "case_v3_storeB.toml")
    assert cfg.paths["root"] == "/lustre/storeB/project/metkl/senorge2/case/case_real_v3"
    assert cfg.folder("hour01", dt.datetime(2026, 12, 1, 12)) == Path(
        "/lustre/storeB/project/metkl/senorge2/case/case_real_v3/raw/hour01/2026/12/01")
    assert cfg.prefix("smhi") == "smhi_Sweden"


def test_paths_and_names(tmp_path):
    cfg = load_config(write_cfg(tmp_path, tmp_path / "case_real_v3"))
    t = dt.datetime(2026, 12, 1, 12)
    d = dt.date(2026, 12, 1)
    assert hourly_name("frost_Norway", "TA", t) == "frost_Norway_TA_2026120112.txt"
    assert daily_name("fmi_Finland", "RR", d) == "fmi_Finland_RR_20261201.txt"
    assert daily_name("frost_Norway", "RR", d, window_label(6)) == \
        "frost_Norway_RR_06to06_20261201.txt"
    assert monthly_name("smhi_Sweden", "TAM", d, "00to00") == "smhi_Sweden_TAM_00to00_202612.txt"
    root = tmp_path / "case_real_v3"
    assert hourly_path(cfg, "frost", "TA_010", t) == \
        root / "raw/hour01/2026/12/01/frost_Norway_TA_010_2026120112.txt"
    assert daily_path(cfg, "smhi", "TAX", d, "18to18") == \
        root / "raw/day/2026/12/01/smhi_Sweden_TAX_18to18_20261201.txt"
    assert monthly_path(cfg, "fmi", "RR", d) == root / "raw/month/2026/fmi_Finland_RR_202612.txt"
    with pytest.raises(ValueError):
        window_label(24)
    with pytest.raises(ConfigError):
        cfg.prefix("dmi")
    with pytest.raises(ConfigError):
        cfg.folder("hour01")           # needs a date


def test_config_refuses_tmp(tmp_path):
    with pytest.raises(ConfigError, match="/tmp"):
        load_config(write_cfg(tmp_path, "/tmp/case_real_v3"))
    with pytest.raises(ConfigError, match="absolute"):
        load_config(write_cfg(tmp_path, "relative/path"))
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.toml")
    bad = tmp_path / "bad.toml"
    bad.write_text("[paths]\nroot = '/x'\n")
    with pytest.raises(ConfigError, match="lacks"):
        load_config(bad)


def test_setup_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", os.environ.get("TMPDIR", ""))
    old = tempfile.tempdir
    try:
        cfg = load_config(write_cfg(tmp_path, tmp_path / "case_real_v3"))
        tmp = cfg.setup_tmp()
        assert tmp.is_dir() and os.environ["TMPDIR"] == str(tmp)
        with tempfile.NamedTemporaryFile() as f:
            assert f.name.startswith(str(tmp))
    finally:
        tempfile.tempdir = old


def test_cli_check_config(tmp_path, capsys):
    assert main(["check-config", "--config", str(write_cfg(tmp_path, tmp_path / "r"))]) == 0
    assert "provider frost: frost_Norway" in capsys.readouterr().out
    assert main(["check-config", "--config", str(tmp_path / "nope.toml")]) == 2


def test_cli_download_arguments(capsys):
    from feedcase.cli import main
    with pytest.raises(SystemExit) as e:
        main(["download", "--config", str(REPO / "config" / "case_v3_storeB.toml"), "--provider", "fmi", "--what", "hourly"])
    assert e.value.code == 2
    assert "FMI downloads need --from" in capsys.readouterr().err


def test_root_override_moves_derived_paths():
    cfg = load_config(REPO / "config" / "case_v3_storeB.toml")
    cfg.override_paths(["root=/lustre/elsewhere/case_real_v3"])
    assert cfg.paths["hour01"] == "/lustre/elsewhere/case_real_v3/raw/hour01/%Y/%m/%d"
    assert cfg.paths["tmp"] == "/lustre/elsewhere/case_real_v3/run/tmp"
