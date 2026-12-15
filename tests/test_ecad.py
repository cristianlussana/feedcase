"""ECA&D build (port of case_ecad_archive_by_date.R), compare, install, guard."""

import datetime as dt
import json
from pathlib import Path

import pytest

from feedcase import ecad
from feedcase.config import ConfigError, load_config

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "case_v3_storeB.toml"
D1, D2 = dt.date(2026, 2, 10), dt.date(2026, 2, 11)

HEAD_SOURCES = ["EUROPEAN CLIMATE ASSESSMENT & DATASET (ECA&D), File created on: 12-08-2026"] + \
    ["header line"] * 21 + \
    [" SOUID,SOUNAME                                 ,CN,LAT      ,LON       ,HGHT,ELEID,  START,    STOP,PARID,PARNAME", ""]
HEAD_DATA = ["EUROPEAN CLIMATE ASSESSMENT & DATASET (ECA&D)"] + ["x"] * 17 + [" STAID,    SOUID,    DATE,   TG, Q_TG"]


def src_line(souid, cn, lat, lon, h, eleid):
    return f"{souid},NAME,{cn},{lat},{lon},{h:>4},{eleid:>5},19500101,20260731,    1,P"


def make_eca(base: Path, el="TG"):
    d = base / el
    d.mkdir(parents=True)
    rows = [src_line(100601, "NO", "+59:56:34", "+010:43:14", 94, f"{el}21"),      # Blindern
            src_line(100700, "NO", "+60:23:18", "+011:33:37", 147, f"{el}11"),
            src_line(100800, "NO", "+78:13:00", "+015:30:00", 28, f"{el}21"),       # Svalbard: outside box
            src_line(100900, "SE", "+59:21:00", "+018:03:00", 44, f"{el}6"),
            src_line(101000, "DK", "+55:40:00", "+012:34:00", 5, f"{el}3"),
            src_line(101100, "DE", "+48:08:00", "+011:34:00", 520, f"{el}3")]      # south of the box
    (d / "sources.txt").write_text("\n".join(HEAD_SOURCES + rows) + "\n", encoding="latin-1")
    (d / "date_timestamp.txt").write_text("EUROPEAN ... File created on: 12-08-2026\n")
    (d / "elements.txt").write_text(
        "\n".join([" x"] * 3 + [f"{e:>5},{desc:<150},0.1 &#176;C    " for e, desc in
                                (("TG3", "Mean temperature 0-0 UT"),
                                 ("TG6", "Mean temperature calculated as weighted average of TN, TX and observations at 06, 12 and 18 UT (5 values)"),
                                 ("TG11", "Mean temperature 18-18 UT"),
                                 ("TG21", "Mean temperature calculated as average of 24 hourly values (0 - 0 UTC)"))]) + "\n",
        encoding="latin-1")
    data = {100601: [(20260209, 5, 0), (20260210, -91, 0), (20260211, -120, 0), (20260211, 999, 0)],
            100700: [(20260210, 0, 0), (20260211, 7, 1)],                          # suspect -> dropped
            100800: [(20260210, -200, 0)],
            100900: [(20260210, -9999, 9), (20260211, 13, 0)],
            101000: [(20260210, 45, 0)]}
    for souid, vals in data.items():
        lines = HEAD_DATA + [f"{1:>6},{souid},{d},{v:>5},{q:>5}" for d, v, q in vals]
        (d / f"{el}_SOUID{souid}.txt").write_text("\n".join(lines) + "\n", encoding="latin-1")
    return base


@pytest.fixture
def cfg(tmp_path):
    c = load_config(CONFIG)
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    c.sections["compare"]["v2_root"] = str(tmp_path / "case_real_v2")
    return c


def test_numbers_and_dms():
    assert ecad.dms("+59:56:34") == pytest.approx(59.942778, abs=1e-6)
    assert ecad.dms("-005:30:00") == -4.5                        # as the R script
    assert ecad._value(-91, ecad.Decimal("0.1")) == "-9.1"
    assert ecad._value(-120, ecad.Decimal("0.1")) == "-12"
    assert ecad._value(0, ecad.Decimal("0.1")) == "0"
    assert ecad._value(5, ecad.Decimal("0.1")) == "0.5"
    assert ecad.r_num(round(10.53, 6)) == "10.53" and ecad.r_num(147) == "147"


def test_build_files_as_the_r_script(cfg, tmp_path):
    eca = make_eca(tmp_path / "ECA")
    s = ecad.build(cfg, D1, D2, ["TG"], str(eca))
    assert s["release"] == "20260812"
    day = Path(cfg.get("ecad", "staging")) / "20260812" / "raw/day/2026/02"
    no10 = (day / "10/ecad_Norway_TG_20260210.txt").read_text()
    assert no10 == ("sourceId;lon;lat;z;value\n"
                    "ECA100601;10.720556;59.942778;94;-9.1\n"
                    "ECA100700;11.560278;60.388333;147;0\n")
    assert (day / "10/ecad_Norway_TG21_20260210.txt").read_text() == \
        "sourceId;lon;lat;z;value\nECA100601;10.720556;59.942778;94;-9.1\n"
    assert (day / "10/ecad_Norway_TG11_20260210.txt").exists()
    # 11 Feb: SN100700 suspect (flag 1) -> no TG11 file; first value of a date wins
    assert (day / "11/ecad_Norway_TG_20260211.txt").read_text() == \
        "sourceId;lon;lat;z;value\nECA100601;10.720556;59.942778;94;-12\n"
    assert not (day / "11/ecad_Norway_TG11_20260211.txt").exists()
    # Sweden 10 Feb: only a missing value -> merged file with the header only, no split file
    assert (day / "10/ecad_Sweden_TG_20260210.txt").read_text() == "sourceId;lon;lat;z;value\n"
    assert not (day / "10/ecad_Sweden_TG6_20260210.txt").exists()
    assert (day / "10/ecad_others_TG3_20260210.txt").read_text().endswith("ECA101000;12.566667;55.666667;5;4.5\n")
    assert not (day / "10/ecad_Finland_TG_20260210.txt").exists()       # no Finnish source at all
    assert s["elements"]["TG"]["sources"] == {"Norway": 2, "Sweden": 1, "Finland": 0, "others": 1}


def test_eleid_guard(cfg, tmp_path):
    eca = make_eca(tmp_path / "ECA")
    cfg.sections["ecad"]["eleids"] = {"TG21": "Mean temperature calculated as average of 24 hourly values (0 - 0 UTC)",
                                       "TG11": "Mean temperature 0-0 UT", "TG3": "Mean temperature 0-0 UT"}
    with pytest.raises(ecad.EcadError) as e:
        ecad.build(cfg, D1, D1, ["TG"], str(eca))
    assert "TG6 not in [ecad.eleids]" in str(e.value) and "TG11 description changed" in str(e.value)
    ecad.build(cfg, D1, D1, ["TG"], str(eca), accept_new=True)          # warnings only


def test_never_inside_case_v2(cfg, tmp_path):
    cfg.sections["ecad"]["staging"] = str(tmp_path / "case_real_v2" / "raw" / "day_newecad")
    with pytest.raises(ConfigError, match="inside CASE v2"):
        ecad.build(cfg, D1, D1, ["TG"], str(make_eca(tmp_path / "ECA")))


def test_compare_and_install(cfg, tmp_path):
    eca = make_eca(tmp_path / "ECA")
    ecad.build(cfg, D1, D2, ["TG"], str(eca))
    stage = Path(cfg.get("ecad", "staging")) / "20260812" / "raw/day"
    ref = tmp_path / "ref" / "raw/day"
    for p in stage.rglob("ecad_*.txt"):                                     # a copy of the build ...
        q = ref / p.relative_to(stage)
        q.parent.mkdir(parents=True, exist_ok=True)
        q.write_bytes(p.read_bytes())
    (ref / "2026/02/10/ecad_Norway_TG_20260210.txt").write_text(            # ... with one change
        "sourceId;lon;lat;z;value\nECA100601;10.720556;59.942778;94;-9.2\nECA100700;11.560278;60.388333;147;0\n")
    (ref / "2026/02/11/ecad_Norway_TG3_20260211.txt").write_text("sourceId;lon;lat;z;value\n")
    rep = ecad.compare(cfg, "20260812", str(ref), D1, D2)
    c = rep["counts"]
    assert c["different"] == 1 and c["lines_changed"] == 1 and c["only_ref"] == 1
    assert c["identical"] == len(list(stage.rglob("ecad_*.txt"))) - 1
    # install into CASE v3 day folders: an old file that the release no longer has is backed up
    old = cfg.folder("day", D2) / "ecad_Norway_TG3_20260211.txt"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("old\n")
    keep = cfg.folder("day", D2) / "frost_Norway_TAM_20260211.txt"
    keep.write_text("frost\n")
    n_staged = len(list(stage.rglob("ecad_*.txt")))
    cnt = ecad.install(cfg, "20260812")
    assert cnt == {"added": n_staged, "removed": 1}
    assert not old.exists() and keep.read_text() == "frost\n"
    back = Path(cfg.get("ecad", "backup")) / "20260812/raw/day/2026/02/11/ecad_Norway_TG3_20260211.txt"
    assert back.read_text() == "old\n"
    assert (cfg.folder("day", D1) / "ecad_Norway_TG_20260210.txt").exists()
    assert json.loads((Path(cfg.get("ecad", "backup")) / "20260812/install.json").read_text())[0]["counts"]["removed"] == 1


def test_install_twice_and_second_build(cfg, tmp_path):
    """A second install, or the install of a later build of the same release (e.g. 1850-1956
    after 1957-2026), never touches the files installed before."""
    eca = make_eca(tmp_path / "ECA")
    ecad.build(cfg, D2, D2, ["TG"], str(eca))
    first = ecad.install(cfg, "20260812")
    assert first["added"] > 0
    f = cfg.folder("day", D2) / "ecad_Norway_TG_20260211.txt"
    before = f.read_text()
    assert ecad.install(cfg, "20260812") == {}                       # nothing left to install
    ecad.build(cfg, D1, D1, ["TG"], str(eca))                        # another period, same release
    second = ecad.install(cfg, "20260812")
    assert second.get("removed", 0) == 0 and second["added"] > 0
    assert f.read_text() == before and (cfg.folder("day", D1) / "ecad_Norway_TG_20260210.txt").exists()
    man = json.loads((Path(cfg.get("ecad", "staging")) / "20260812/manifest.json").read_text())
    assert all(b.get("installed") for b in man["builds"])


def test_install_old_manifest_without_marks(cfg, tmp_path):
    """Manifest of a build installed before the marks existed: empty staging -> skipped."""
    eca = make_eca(tmp_path / "ECA")
    ecad.build(cfg, D2, D2, ["TG"], str(eca))
    ecad.install(cfg, "20260812")
    man_p = Path(cfg.get("ecad", "staging")) / "20260812/manifest.json"
    man = json.loads(man_p.read_text())
    for b in man["builds"]:
        b.pop("installed")
    man_p.write_text(json.dumps(man))
    c = ecad.install(cfg, "20260812")
    assert c == {"dates_without_staged_files": 1}
    assert (cfg.folder("day", D2) / "ecad_Norway_TG_20260211.txt").exists()
