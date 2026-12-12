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
