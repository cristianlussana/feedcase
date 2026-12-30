"""Test settings: pytest's temporary files never go to /tmp.

Order: --basetemp on the command line; else $FEEDCASE_TEST_TMP; else the CASE v3
test folder on Lustre (PPI). If none applies, the tests stop with a message.
"""

import os
import tempfile
from pathlib import Path

import pytest

LUSTRE_DEFAULT = "/lustre/storeB/project/metkl/senorge2/case/case3_test/pytest_feedcase"


def pytest_configure(config):
    base = config.option.basetemp
    if not base:
        base = os.environ.get("FEEDCASE_TEST_TMP")
        if not base and Path(LUSTRE_DEFAULT).parent.is_dir():
            base = LUSTRE_DEFAULT
        if not base:
            pytest.exit("set FEEDCASE_TEST_TMP (or --basetemp) to a folder that is not /tmp", 2)
        config.option.basetemp = base
    if os.path.normpath(str(base)).startswith(("/tmp", "/var/tmp", "/dev/shm")):
        pytest.exit(f"basetemp {base} is under /tmp: not allowed", 2)
    Path(base).parent.mkdir(parents=True, exist_ok=True)
    os.environ["TMPDIR"] = str(Path(base).parent)
    tempfile.tempdir = str(Path(base).parent)
    # the tests check file contents, not crash safety: no fsync (each costs much time on Lustre)
    os.environ["FEEDCASE_TEST_NO_FSYNC"] = "1"


PRODUCTION_V2 = "/lustre/storeB/project/metkl/senorge2/case/case_real_v2"
# the real MET Nordic station files (PWS): the daily cycles in the tests read them on PPI
PRODUCTION_PWS = ("/lustre/arkivB/", "/lustre/storeB/project/metkl/klinogrid/")


@pytest.fixture(autouse=True)
def _no_real_case_v2(monkeypatch, tmp_path):
    """Never read the real CASE v2 tree or the real PWS station files in a test (on PPI it exists, and scanning it made the cycle
    tests slow and dependent on real data): [compare] v2_root at its production value -> an empty
    folder of the test. Tests that need CASE v2 files set their own v2_root."""
    from feedcase.config import Config
    orig = Config.get

    def get(self, section, key, default=None):
        v = orig(self, section, key, default)
        if section == "compare" and key == "v2_root" and str(v).rstrip("/") == PRODUCTION_V2:
            return str(tmp_path / "no_case_v2")
        if section == "pws" and key in ("ta", "rr") and isinstance(v, list) and any(
                str(x).startswith(PRODUCTION_PWS) for x in v):
            return [str(tmp_path / "no_pws" / f"obs_{key}_%Y%m%dT%HZ.txt")]
        return v
    monkeypatch.setattr(Config, "get", get)
