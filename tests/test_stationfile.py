import math

import pytest

from feedcase.stationfile import (HEADER, Row, format_number, merge_rows, read_station_file,
                                  update_station_file, write_station_file)


@pytest.mark.parametrize("x, expected", [
    # values seen in CASE v2 files (R write.table output)
    (27.673333333333332, "27.6733333333333"),
    (64.28277777777778, "64.2827777777778"),
    (10.72, "10.72"),
    (59.9423, "59.9423"),
    (147.0, "147"),
    (94, "94"),
    (0.8, "0.8"),
    (9.317, "9.317"),
    (-0.7, "-0.7"),
    (1017.9, "1017.9"),
    (0.0, "0"),
    (-13.2, "-13.2"),
    # R's choice between fixed and scientific notation (scipen = 0)
    (0.001, "0.001"),          # tie (5 characters) -> fixed
    (0.0001, "1e-04"),
    (0.00015, "0.00015"),
    (100000.0, "1e+05"),
    (123456.0, "123456"),
    (1e15, "1e+15"),
    (0.1 + 0.2, "0.3"),        # 15 significant digits
    (None, "NA"),
    (math.nan, "NA"),
])
def test_format_number_like_r(x, expected):
    assert format_number(x) == expected


def test_row_from_values():
    r = Row.from_values("METSN18700:0", 10.72, 59.9423, 94, 7.8)
    assert r.line() == "METSN18700:0;10.72;59.9423;94;7.8"
    assert Row.from_values("FMI100683:fmi", 25.54916, 60.30373, None, 4.8).line() == \
        "FMI100683:fmi;25.54916;60.30373;NA;4.8"
    with pytest.raises(ValueError):
        Row.from_values("bad;id", 1, 2, 3, 4)


def test_write_read_identical(tmp_path):
    # lines copied from CASE v2 files (frost_Norway_TA_2026120112.txt, fmi_Finland_TA_...)
    text = (HEADER + "\n"
            "METSN289700:0;27.6733333333333;64.2827777777778;147;0.8\n"
            "METSN43810:0;6.3675;58.764467;311;9.6\n"
            "FMI100683:fmi;25.54916;60.30373;2;4.8\n")
    src = tmp_path / "in.txt"
    src.write_text(text)
    rows = read_station_file(src)
    out = tmp_path / "sub" / "out.txt"
    assert write_station_file(out, rows)
    assert out.read_bytes() == text.encode()           # byte-identical
    assert not (tmp_path / "sub" / "out.txt.part").exists()


def test_write_nothing_without_rows(tmp_path):
    assert write_station_file(tmp_path / "empty.txt", []) is False
    assert not (tmp_path / "empty.txt").exists()


def test_read_rejects_bad_files(tmp_path):
    bad = tmp_path / "bad.txt"
    bad.write_text("id;lon;lat;z;value\nA;1;2;3;4\n")
    with pytest.raises(ValueError, match="header"):
        read_station_file(bad)
    bad.write_text(HEADER + "\nA;1;2;3\n")
    with pytest.raises(ValueError, match="5 fields"):
        read_station_file(bad)


def test_empty_file_has_no_stations(tmp_path):
    # CASE v2 has some 0-byte files (e.g. smhi_Sweden_UU_2022070421.txt), copied by copyv2
    empty = tmp_path / "empty.txt"
    empty.write_text("")
    assert read_station_file(empty) == []
    stats = update_station_file(empty, [_r("A", 1.0)])
    assert stats.written
    assert read_station_file(empty) == [_r("A", 1.0)]


def _r(sid, value, lon=10.0):
    return Row.from_values(sid, lon, 60.0, 100, value)


def test_merge_rows():
    old = [_r("A", 1), _r("B", 2), _r("C", 3)]
    new = [_r("B", 2), _r("C", 30), _r("D", 4)]
    rows, st = merge_rows(old, new)
    assert [r.sourceId for r in rows] == ["A", "B", "C", "D"]   # old order, then new
    assert [r.value for r in rows] == ["1", "2", "30", "4"]     # newest value wins
    assert (st.kept, st.updated, st.added, st.unchanged) == (1, 1, 1, 1)


def test_merge_newer_coordinates_win():
    rows, st = merge_rows([_r("A", 1, lon=10.0)], [_r("A", 1, lon=10.5)])
    assert rows[0].lon == "10.5" and st.updated == 1


def test_merge_rejects_duplicates():
    with pytest.raises(ValueError, match="twice"):
        merge_rows([], [_r("A", 1), _r("A", 2)])


def test_update_station_file(tmp_path):
    f = tmp_path / "2026" / "12" / "01" / "frost_Norway_TA_2026120112.txt"
    st = update_station_file(f, [_r("A", 1), _r("B", 2)])
    assert st.written and st.added == 2
    first = f.read_text()
    # same data again: nothing to write, file untouched
    mtime = f.stat().st_mtime_ns
    st = update_station_file(f, [_r("A", 1)])
    assert not st.written and st.unchanged == 1 and st.kept == 1
    assert f.stat().st_mtime_ns == mtime and f.read_text() == first
    # a later, smaller download never removes stations
    st = update_station_file(f, [_r("B", 5)])
    assert st.written and st.kept == 1 and st.updated == 1
    assert f.read_text() == HEADER + "\nA;10;60;100;1\nB;10;60;100;5\n"


def test_update_with_no_new_rows_keeps_file(tmp_path):
    f = tmp_path / "x.txt"
    update_station_file(f, [_r("A", 1)])
    st = update_station_file(f, [])
    assert not st.written and st.kept == 1
    assert f.exists()
    st = update_station_file(tmp_path / "none.txt", [])
    assert not st.written and not (tmp_path / "none.txt").exists()
