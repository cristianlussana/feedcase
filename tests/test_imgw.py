"""Poland (imgw): replies shaped as in the step-0 runs of 1 Jan 2027."""

import datetime as dt
import io
import json
import zipfile
from pathlib import Path

import pytest

from feedcase.config import load_config
from feedcase.http import HttpError
from feedcase.providers.imgw import Imgw, rain_days
from feedcase.stationfile import read_station_file
from tests.fakes import FakeHttp, FakeResponse

ROOT = Path(__file__).resolve().parents[1]
T = dt.datetime(2027, 1, 2, 18, 3)
MIN = dt.timedelta(minutes=1)
SYN, AUTO, GAUGE = "353140200", "249180010", "250180460"      # Swinoujscie (WMO 12200), Pszczyna, Adamowice
KODY = ("LP.;Kod 9-znakowy;Nazwa stacji;Rzeka;Rok;Szer;Dl;Wysokosc\n"
        f"1;{AUTO};Pszczyna;Pszczynka (2116);1954;49 59 44;18 55 09;270\n")
TELE = "/datastore/getfiledown/Arch/Telemetria/Meteo/"
ARCH = "/data/dane_pomiarowo_obserwacyjne/dane_meteorologiczne/"
HEAD = {"terminowe/synop": ("s_t", "NSP,POST,ROK,MC,DZ,GG,KRWR,WKRWR,FWR,WFWR,TEMP,WTEMP,WLGW,WWLGW,PPPM,WPPPM"),
        "terminowe/klimat": ("k_t", "NSP,POST,ROK,MC,DZ,GG,TEMP,WTEMP,WLGW,WWLGW,FWR,WFWR"),
        "dobowe/synop": ("s_d", "NSP,POST,ROK,MC,DZ,TMAX,WTMAX,TMIN,WTMIN,STD,WSTD,SMDB,WSMDB"),
        "dobowe/klimat": ("k_d", "NSP,POST,ROK,MC,DZ,TMAX,WTMAX,TMIN,WTMIN,STD,WSTD,SMDB,WSMDB"),
        "dobowe/opad": ("o_d", "NSP,POST,ROK,MC,DZ,SMDB,WSMDB,ROOP")}


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config" / "case_v3_storeB.toml")
    c.override_paths([f"root={tmp_path}/case_real_v3"])
    return c


class Dem:
    def elevation(self, lat, lon):
        return 100.0


def value(cfg, name):
    p = next((Path(cfg.paths["root"]) / "eu/poland/raw").rglob(name), None)
    return {r.sourceId: r.value for r in read_station_file(p)} if p else None


def zipped(**files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, t in files.items():
            z.writestr(n + ".csv", t.encode("utf-8" if t.startswith("\ufeff") else "cp1250"))
    return b.getvalue()


def site(files, telemetry=None, down=()):
    """Fake IMGW site. files {"terminowe/synop/2026/2026_12_s.zip": (listing stamp, zip)}."""
    def route(url, params):
        p = url.split("imgw.pl", 1)[1]
        if any(d in p for d in down):
            raise HttpError("HTTP 503")
        if p.endswith("kody_stacji.csv"):
            return FakeResponse(200, KODY)
        if p.startswith(TELE):
            data = (telemetry or {}).get(p.rsplit("_", 1)[1])
            return FakeResponse(200, data or "The requested URL was not found")        # missing = HTTP 200 and a page
        p = p[len(ARCH):]
        if p in files:
            return FakeResponse(200, files[p][1])
        top = "/".join(p.split("/")[:2])
        pre, head = HEAD[top]
        if p.endswith("_format.txt"):
            return FakeResponse(200, "")
        if "_nag" in p:
            return FakeResponse(200, ",".join(f'"{c}"' for c in head.split(",")))
        names = {f[len(p):]: s for f, (s, _) in files.items() if f.startswith(p)}
        if p == top + "/":
            names = {**{n.split("/")[0] + "/": "2026-12-04 07:40" for n in names}, f"{pre}_nag%c5%82%c3%b3wek.csv": "2026-01-19 09:17"}
        return FakeResponse(200, '<a href="?C=N;O=D">Name</a><a href="/data/">Parent</a>' + "".join(
            f'<tr><td><a href="{n}">{n}</a></td><td align="right">{s}  </td><td align="right">1.5M</td></tr>' for n, s in names.items()))
    return route


# ---------------------------------------------------------------------------------- live
def meteo(now):
    """Reply at `now`: rain and wind 20 minutes old, every 10 min; temperature 40 minutes old, every 20 min."""
    a, b = (now - 20 * MIN), (now - 40 * MIN)
    a, b = a.replace(minute=a.minute // 10 * 10, second=0), b.replace(minute=b.minute // 20 * 20, second=0)
    f = {"temperatura_powietrza": (b.hour + b.minute / 100, b), "wilgotnosc_wzgledna": (80.4, a),
         "wiatr_srednia_predkosc": (3.0, a), "wiatr_kierunek": (200, a),
         "wiatr_predkosc_maksymalna": (5 + a.minute / 10, a), "wiatr_poryw_10min": (11, dt.datetime(2026, 12, 30)),
         "opad_10min": (0.1, a)}
    out = []
    for sid, lon, lat, z in ((AUTO, 18.919, 49.9956, 270), (SYN, 14.2423, 53.9234, None), ("999999999", None, None, None)):
        r = {"kod_stacji": sid, "lon": lon, "lat": lat, "wysokosc_npm": z}
        for k, (v, t) in f.items():
            r[k], r[k + "_data"] = str(v), f"{t:%Y-%m-%d %H:%M:%S}"
        if sid == SYN:
            r["temperatura_powietrza"] = r["temperatura_powietrza_data"] = None
        out.append(r)
    return out


def synop(now):
    h = (now - 15 * MIN)
    return [{"id_stacji": "12200", "data_pomiaru": f"{h:%Y-%m-%d}", "godzina_pomiaru": str(h.hour), "temperatura": "3.5",
             "predkosc_wiatru": "3", "kierunek_wiatru": "160", "wilgotnosc_wzgledna": "86.6", "suma_opadu": "4.6", "cisnienie": "990.3"},
            {"id_stacji": "12650", "data_pomiaru": f"{h:%Y-%m-%d}", "godzina_pomiaru": str(h.hour), "temperatura": "-9",
             "predkosc_wiatru": None, "kierunek_wiatru": None, "wilgotnosc_wzgledna": None, "suma_opadu": None, "cisnienie": None}]


def save(cfg, start, minutes, fail=lambda now: False):
    now = [start]

    def live(url, params):
        if fail(now[0]):
            raise HttpError("HTTP 503")
        if url.endswith("kody_stacji.csv"):
            return FakeResponse(200, KODY)
        return FakeResponse(200, json.dumps(meteo(now[0]) if url.endswith("meteo") else synop(now[0])))

    def sleep(s):
        now[0] += dt.timedelta(seconds=s)
    p = Imgw(cfg, FakeHttp(live), Dem())
    return p.save(minutes, 300, clock=lambda: now[0], sleep=sleep, tick=lambda: (now[0] - start).total_seconds()), p


def test_live(cfg):
    good, p = save(cfg, T, 180)
    assert good == 2 * 37
    p.hourly(dt.datetime(2027, 1, 2, 17), dt.datetime(2027, 1, 2, 21))
    s = "_2027010219.txt"
    a, w = f"IMGW{AUTO}", f"IMGW{SYN}"
    assert value(cfg, "imgw_Poland_TA" + s) == {a: "19", w: "3.5"}             # value at 19:00; synop service where missing
    assert value(cfg, "imgw_Poland_RR_1" + s) == {a: "0.6", w: "0.6"}          # six values 18:10 .. 19:00
    assert value(cfg, "imgw_Poland_FG" + s) == {a: "10", w: "10"}              # highest of the six, not the old gust
    assert value(cfg, "imgw_Poland_UU" + s) == {a: "80", w: "80"}
    assert value(cfg, "imgw_Poland_PR" + s) == {w: "990.3"}
    assert value(cfg, "imgw_Poland_RR_1_2027010217.txt") is None               # not all six saved: no RR_1
    f = next(Path(cfg.paths["root"]).rglob("imgw_Poland_TA" + s))
    assert {r.sourceId: r.z for r in read_station_file(f)} == {a: "270", w: "100"}      # source, DEM


def test_interruption(cfg):
    """The saver stops for a while (maintenance): the hours before and after are complete, those within are left out."""
    _, p = save(cfg, T, 300, fail=lambda now: dt.datetime(2027, 1, 2, 20, 0) < now < dt.datetime(2027, 1, 2, 21, 0))
    p.hourly(dt.datetime(2027, 1, 2, 17), dt.datetime(2027, 1, 2, 22))
    have = [h for h in range(18, 23) if value(cfg, f"imgw_Poland_RR_1_20270102{h}.txt")]
    assert have == [19, 22]                                      # 18: saver started too late; 20, 21: values missing


def test_saver_state(cfg):
    _, p = save(cfg, T, 30)
    assert p.check_saver(T + dt.timedelta(hours=2)) == {}
    with pytest.raises(RuntimeError, match="nothing saved"):
        p.check_saver(T + dt.timedelta(hours=5))
    with pytest.raises(RuntimeError, match="no saved replies"):
        p.hourly(T + dt.timedelta(days=3), T + dt.timedelta(days=4))
    bad = next(p.raw.rglob("*.json.gz"))
    bad.write_bytes(bad.read_bytes()[:50])                       # a damaged file is skipped
    p.hourly(T.replace(minute=0), T.replace(minute=0))
    p.clean(T + dt.timedelta(days=30))
    assert list(p.raw.rglob("*.json.gz"))
    p.clean(T + dt.timedelta(days=31))
    assert not list(p.raw.rglob("*.json.gz"))


# ---------------------------------------------------------------------------------- archives
def test_rain_days():
    d = lambda n: dt.date(1980, 1, n)
    rows = {d(2): (1.5, ""), d(4): (0.0, "8"), d(5): (9.0, ""), d(6): (2.0, ""), d(8): (30.0, "Z")}
    got = rain_days(rows, d(1), d(9), True)
    assert got == {d(1): 0, d(2): 1.5, d(3): 0, d(6): 2.0, d(7): 0, d(9): 0}        # 4 not measured, 5 and 8 sums of days
    assert rain_days(rows, d(1), d(9), False) == {d(2): 1.5, d(5): 9.0, d(6): 2.0}
    new = {dt.date(2024, 1, 2): (1.5, "")}                       # since 2024 every day has a row
    assert rain_days(new, dt.date(2024, 1, 1), dt.date(2024, 1, 3), True) == {dt.date(2024, 1, 2): 1.5}


def test_daily_history(cfg):
    """Day definitions; the climate stations before and after 1 Jan 1971; no range of the next year."""
    def k(y, m, d, rest):
        return f'"{AUTO}","PSZCZYNA","{y}","{m:02d}","{d:02d}",{rest}\n'
    files = {"dobowe/klimat/1966_1970/1970_k.zip": ("2017-12-06 13:54", zipped(k_d_1970=k(1970, 12, 31, '5.0,"",-3.0,"",1.0,"",0.0,"9"'),
                                                                               k_d_t_1970="1,2,3,4,5,6")),
             "dobowe/klimat/1971_1975/1971_k.zip": ("2017-12-06 13:54", zipped(k_d_1971=k(1971, 1, 1, '6.0,"",0.0,"8",2.0,"",0.0,"8"'))),
             "dobowe/opad/1966_1970/1970_o.zip": ("2017-12-06 13:54", zipped(o_d_1970=f'{GAUGE},ADAMOWICE,1970,12,30,4.2,,W\n')),
             "dobowe/synop/1966_1970/1966_1970_200_s.zip": ("2017-12-06 13:54", zipped(
                 s_d_200_1970=f'{SYN},X,1970,12,31,7.0,,1.0,,3.0,,2.5,\n{SYN},X,1969,12,31,9.0,,1.0,,3.0,,2.5,\n'))}
    p = Imgw(cfg, FakeHttp(site(files)), Dem())
    out = p.history("daily", dt.date(1970, 1, 1), dt.date(1971, 12, 31))
    assert {Path(k).name: n for k, (n, _) in out.items()}["imgw_Poland_RR_19710101.txt"] == 3      # all sources counted
    a, w, g = f"IMGW{AUTO}", f"IMGW{SYN}", f"IMGW{GAUGE}"
    assert value(cfg, "imgw_Poland_RR_19710101.txt") == {a: "0", w: "2.5", g: "0"}          # RR of D+1; dry day filled
    assert value(cfg, "imgw_Poland_RR_19701231.txt") == {g: "4.2"}
    assert value(cfg, "imgw_Poland_TAX_20to20_19701231.txt") == {a: "5"}
    assert value(cfg, "imgw_Poland_TAN_20to20_19701231.txt") == {a: "-3"}
    assert value(cfg, "imgw_Poland_TAX_19701231.txt") == {w: "7"}                           # synop: always 18->18
    assert value(cfg, "imgw_Poland_TAM_19701231.txt") == {a: "1", w: "3"}
    assert value(cfg, "imgw_Poland_TAX_19710101.txt") == {a: "6"}
    assert value(cfg, "imgw_Poland_TAN_19710101.txt") is None and value(cfg, "imgw_Poland_RR_19710102.txt") is None     # status 8
    assert value(cfg, "imgw_Poland_TAX_19691231.txt") is None                               # other years of the block


def test_line_of_names(cfg):
    """A file with a line of column names (rain gauges, August 2025): skipped if the order is right, else an error."""
    names = "kansp,kapost,dorok,domc,dodz,dosmdb,dowsmdb,doroop\n"
    f = "dobowe/opad/2025/2025_08_o.zip"
    for head, ok in ((names, True), (names.replace("dosmdb,dowsmdb", "dowsmdb,dosmdb"), False)):
        p = Imgw(cfg, FakeHttp(site({f: ("x", zipped(o_d_08_2025=head + f"{GAUGE},X,2025,08,01,0.8,,W\n"))})), Dem())
        if ok:
            assert p.days("dobowe/opad", [f]) == {("RR", dt.date(2025, 8, 2)): {GAUGE: 0.8}}
        else:
            with pytest.raises(RuntimeError, match="not understood"):
                p.days("dobowe/opad", [f])


def tele(y, m, ta):
    L = {"B00300S": [], "B00703A": [], "B00606S": [], "B00916A": [f"{AUTO};B00916A;{y}-{m:02d}-01 01:00;980"]}
    for k in range(0, 13):
        t = dt.datetime(y, m, 1) + 10 * k * MIN
        L["B00300S"].append(f"{AUTO};B00300S;{t:%Y-%m-%d %H:%M};{str(ta).replace('.', ',')};")
        L["B00703A"].append(f"{AUTO};B00703A;{t:%Y-%m-%d %H:%M};{k}")
    L["B00606S"].append(f"{AUTO};B00606S;{y}-{m:02d}-01 01:00;0.3")
    return zipped(**{f"{c}_{y}_{m:02d}": "\ufeff" + "\n".join(v) for c, v in L.items()})        # BOM as in 2008


def test_hourly_history(cfg):
    """Telemetry, then the validated values, which win; evening reading of the old climate stations at 20 UTC."""
    row = f'{AUTO},X,2008,1,1,1,-1.5,,90,,0,8\n{AUTO},X,2008,1,1,18,2.0,,90,,4,\n'
    old = f'{AUTO},X,1970,12,31,18,2.0,,90,,4,\n{AUTO},X,1970,12,31,12,3.0,,,8,4,\n'
    syn = f'{SYN},X,2008,1,1,1,999,,2,,1.0,,80,,1001.5,\n{SYN},X,2008,1,1,2,90,,2,,1.0,,80,,0,8\n'
    syn += '350150510,X,2008,1,1,3,90,,2,,-9.0,,80,,1571.7,\n'
    files = {"terminowe/klimat/2008/2008_01_k.zip": ("2017-11-17 09:52", zipped(k_t_01_2008=row)),
             "terminowe/klimat/1966_1970/1970_k.zip": ("2017-12-06 13:54", zipped(k_t_1970=old)),
             "terminowe/synop/2008/2008_200_s.zip": ("2017-11-17 09:52", zipped(s_t_200_2008=syn))}
    http = FakeHttp(site(files, {"2008-01.ZIP": tele(2008, 1, -1.2)}))
    p = Imgw(cfg, http, Dem())
    p.history("hourly", dt.date(2008, 1, 1), dt.date(2008, 1, 31))
    top = value(cfg, "imgw_Poland_TA_2008010103.txt")
    assert top["IMGW350150510"] == "-9" and value(cfg, "imgw_Poland_PR_2008010103.txt") is None      # Sniezka: no PR
    a, w = f"IMGW{AUTO}", f"IMGW{SYN}"
    assert value(cfg, "imgw_Poland_TA_2008010101.txt") == {a: "-1.5", w: "1"}
    assert value(cfg, "imgw_Poland_TA_2008010102.txt") == {a: "-1.2", w: "1"}
    assert value(cfg, "imgw_Poland_TA_2008010100.txt") == {a: "-1.2"}       # first line of the file, after the BOM
    assert not p.no_position
    assert value(cfg, "imgw_Poland_FG_2008010101.txt") == {a: "6"} and value(cfg, "imgw_Poland_RR_1_2008010101.txt") == {a: "0.3"}
    assert value(cfg, "imgw_Poland_PR_2008010101.txt") == {w: "1001.5"} and value(cfg, "imgw_Poland_PR_2008010102.txt") is None
    assert value(cfg, "imgw_Poland_DD_2008010101.txt") is None and value(cfg, "imgw_Poland_DD_2008010102.txt") == {w: "90"}
    assert value(cfg, "imgw_Poland_TA_2008010118.txt") == {a: "2"}
    p.history("hourly", dt.date(1970, 12, 1), dt.date(1970, 12, 31))
    assert value(cfg, "imgw_Poland_TA_1970123120.txt") == {a: "2"} and value(cfg, "imgw_Poland_TA_1970123118.txt") is None
    assert value(cfg, "imgw_Poland_TA_1970123112.txt") == {a: "3"} and value(cfg, "imgw_Poland_UU_1970123112.txt") is None


def test_archive_round(cfg):
    """Only new or replaced files; validated values win over telemetry that comes later; a failure is tried again."""
    row = f'{SYN},X,2026,12,1,1,90,,2,,%s,,80,,1001.5,\n{AUTO},X,2026,12,1,1,90,,2,,%s,,80,,1001.5,\n'
    f = "terminowe/synop/2026/2026_12_s.zip"
    files = {f: ("2027-01-07 10:00", zipped(s_t_12_2026=row % (1, 1))),
             "terminowe/synop/2026/2026_08_s.zip": ("2026-09-30 09:52", b"old"),             # older than archive_since
             "dobowe/opad/2026/2026_09_o.zip": ("2026-12-17 10:10", zipped(o_d_09_2026=f'{GAUGE},X,2026,9,30,4.2,,W\n')),
             "terminowe/klimat/2026/2026_01_k.zip": ("2026-06-24 10:00", b""), "dobowe/klimat/2026/2026_01_k.zip": ("2026-06-24 10:00", b""),
             "dobowe/synop/2026/2026_01_s.zip": ("2026-06-24 10:00", b"")}
    now, seen = dt.datetime(2027, 1, 8, 22, 5), []

    def run(now=now, **kw):
        http = FakeHttp(site(files, **kw))
        p = Imgw(cfg, http, Dem())
        out = p.archive(now, lambda part: seen.append(len(part)))
        return out, [u.rsplit("/", 1)[1] for u, _ in http.calls if u.endswith("s.zip") or u.endswith("o.zip")]
    with pytest.raises(RuntimeError, match="dobowe/opad 2026"):
        run(down=("2026_09_o",))
    assert value(cfg, "imgw_Poland_TA_2026120101.txt") == {f"IMGW{SYN}": "1", f"IMGW{AUTO}": "1"}
    out, got = run()
    assert got == ["2026_09_o.zip"] and value(cfg, "imgw_Poland_RR_20261001.txt") == {f"IMGW{GAUGE}": "4.2"}
    assert run() == ({}, [])                                     # nothing new
    files[f] = ("2027-01-10 10:00", zipped(s_t_12_2026=row % (2, 2)))
    assert run()[1] == ["2026_12_s.zip"]                         # replaced by IMGW
    out, got = run(telemetry={"2026-12.zip": tele(2026, 12, 7.7)})
    assert got == ["2026_12_s.zip"]                              # once more after the telemetry of that month
    assert value(cfg, "imgw_Poland_TA_2026120101.txt")[f"IMGW{AUTO}"] == "2"
    assert value(cfg, "imgw_Poland_TA_2026120102.txt") == {f"IMGW{AUTO}": "7.7"}
    assert seen and all(seen)


def test_archive_down(cfg):
    """IMGW down: stop after three failures instead of waiting for every file."""
    http = FakeHttp(site({}, down=("terminowe", "dobowe")))
    with pytest.raises(RuntimeError, match="next night"):
        Imgw(cfg, http, Dem()).archive(dt.datetime(2027, 1, 8, 22, 5))
    assert sum("terminowe" in u or "dobowe" in u for u, _ in http.calls) == 3


def test_positions(cfg):
    """Two lists that agree win over the live position; the code gives the degree square."""
    meta = cfg.folder("meta")
    meta.mkdir(parents=True)
    (meta / "imgw_live_stations.json").write_text(json.dumps({AUTO: [18.5, 49.5, 271], "249180180": [18.1, 49.1, None]}))
    pos = Imgw(cfg, FakeHttp(site({})), Dem()).positions()
    assert pos[AUTO] == (18.91917, 49.99556, 271)                # kody_stacji and the package agree; height of the live list
    assert pos["249180180"] == (18.1, 49.1, None)                # two lists that disagree: live first
    assert len(pos) > 1990 and all(int(s[1:3]) - .05 <= p[1] <= int(s[1:3]) + 1.05 for s, p in pos.items())


def test_command(cfg, tmp_path, monkeypatch, capsys):
    from feedcase.cli import main
    monkeypatch.setattr("feedcase.providers.imgw.Imgw.save", lambda self, m, e: 3 if (m, e) == (65, 300) else 0)
    conf = ["--config", str(ROOT / "config/case_v3_storeB.toml"), "--path", f"root={tmp_path}/v3"]
    assert main(["imgw-save", *conf]) == 0 and "3 good replies" in capsys.readouterr().out
    assert main(["imgw-save", *conf, "--minutes", "1"]) == 1
    assert main(["download", "--provider", "imgw", "--what", "daily", "--from", "1951-01-01", "--elements", "TA", *conf]) == 2
