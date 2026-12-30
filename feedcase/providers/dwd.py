"""Germany: DWD Climate Data Center open data (new in CASE v3, decided 29-30 Dec 2026; project doc
case_v3_eu_design.md). No key. Base https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/

Files: one zip per station and product (`produkt_*.txt` inside, `;`-separated, -999 missing, MESS_DATUM in UTC,
stamped at the END of the period); station lists `*Beschreibung_Stationen.txt` in each folder (id, from, to,
elevation, lat, lon, name, state). Station id `DWD<5-digit id>`, lon/lat/z from the list.

Live (eu_hourly), the five 10-minute `now` products (today only, refreshed every 10 min). Hour H = (H-1, H]:
    TA = TT_10, UU = RF_10, FF = FF_10, DD = DD_10 at H:00; RR_1 = sum of the six RWS_10 (H-1:10 .. H:00);
    FG = max FX_10; TAX_1 / TAN_1 = max TX_10 / min TN_10 (six values, else not written).
Catch-up (eu_catchup), hourly `recent` (refreshed once a day): TU (TA TT_TU, UU RF_TU), RR (RR_1 R1),
    FF (FF F, DD D), P0 (PR = P, pressure at sea level; the only PR source, CASE PR = sea level).
Daily, `recent` (daily) and `historical`, shifted to the CASE v3 convention (period check 30 Dec 2026):
    RR of D+1 = RS of D (more_precip; RSK of daily/kl where RS is missing), 06->06 dated by the start day;
    TAM of D = TMK of D (calendar day). TXK/TNK are calendar-day extremes: not used (CASE TAX/TAN come from
    the hourly files, [aggregate]).
"""

from __future__ import annotations

import datetime as dt
import io
import logging
import re
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..names import daily_path, hourly_path
from ..stationfile import Row, update_station_file
from .frost import round_case

log = logging.getLogger("feedcase.dwd")

BASE = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate"
DECIMALS = {"TA": 1, "UU": 0, "PR": 1, "FF": 1, "DD": 0, "FG": 1, "RR_1": 1, "TAX_1": 1, "TAN_1": 1,
            "RR": 1, "TAM": 1}
# 10-minute products: folder, columns used
TEN = {"air_temperature": ("TT_10", "RF_10"), "precipitation": ("RWS_10",),
       "extreme_temperature": ("TX_10", "TN_10"), "wind": ("FF_10", "DD_10"), "extreme_wind": ("FX_10",)}
# hourly products: folder -> {column: CASE code}
HOURLY = {"air_temperature": {"TT_TU": "TA", "RF_TU": "UU"}, "precipitation": {"R1": "RR_1"},
          "wind": {"F": "FF", "D": "DD"}, "pressure": {"P": "PR"}}
HOURLY_CODES = ("TA", "UU", "PR", "FF", "DD", "FG", "RR_1", "TAX_1", "TAN_1")
DAILY_CODES = ("RR", "TAM")


def parse_listing(html: str) -> list[str]:
    return re.findall(r'href="([^"?/]+\.(?:zip|txt))"', html)


def station_of(name: str) -> str | None:
    m = re.search(r"_(\d{5})_", name)
    return m.group(1) if m else None


def parse_stations(text: str) -> dict[str, tuple[float, float, float]]:
    """id -> (lon, lat, z) from a Beschreibung_Stationen.txt."""
    out = {}
    for line in text.splitlines():
        f = line.split()
        if len(f) >= 6 and f[0].isdigit() and len(f[0]) <= 5:
            try:
                out[f"{int(f[0]):05d}"] = (float(f[5]), float(f[4]), float(f[3]))
            except ValueError:
                continue
    return out


def parse_product(data: bytes, lo: str | None = None, hi: str | None = None) -> list[dict]:
    """Rows of the produkt_*.txt inside a station zip (columns stripped, -999 -> None); only rows with
    lo <= MESS_DATUM <= hi (strings of the file's own length, compared as text) when given."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        member = next((m for m in z.namelist() if m.startswith("produkt_")), None)
        if member is None:
            return []
        text = z.read(member).decode("latin-1")
    lines = text.splitlines()
    if not lines:
        return []
    head = [c.strip() for c in lines[0].split(";")]
    rows = []
    for line in lines[1:]:
        vals = [v.strip() for v in line.split(";")]
        if len(vals) < len(head) - 1:
            continue
        if lo is not None:
            m = vals[1]
            if m < lo[:len(m)] or m > hi[:len(m)]:
                continue
        r = {}
        for k, v in zip(head, vals):
            if k == "eor":
                continue
            if k in ("STATIONS_ID", "MESS_DATUM"):
                r[k] = v
                continue
            try:
                x = float(v)
            except ValueError:
                x = None
            r[k] = None if x is None or x == -999 else x
        rows.append(r)
    return rows


def stamp(s: str) -> dt.datetime:
    fmt = {12: "%Y%m%d%H%M", 10: "%Y%m%d%H", 8: "%Y%m%d"}[len(s)]
    return dt.datetime.strptime(s, fmt)


class Dwd:
    stream = "dwd"

    def __init__(self, cfg, http, threads: int | None = None):
        self.cfg, self.http = cfg, http
        self.url = cfg.get("dwd", "url", BASE).rstrip("/")
        self.threads = int(threads or cfg.get("dwd", "threads", 4))
        self._stations = {}
        self.cache = None          # Path: keep downloaded zips (history back-fill: one download, many years)

    # ---------------------------------------------------------------- access
    def folder(self, path: str) -> list[str]:
        r = self.http.get(f"{self.url}/{path}/")
        return parse_listing(r.content.decode("latin-1")) if r.status_code == 200 else []

    def stations(self, path: str, names: list[str]) -> dict:
        if path not in self._stations:
            desc = [n for n in names if n.endswith("Beschreibung_Stationen.txt")]
            st = {}
            for d in desc:
                r = self.http.get(f"{self.url}/{path}/{d}")
                if r.status_code == 200:
                    st.update(parse_stations(r.content.decode("latin-1")))
            self._stations[path] = st
        return self._stations[path]

    def zips(self, path: str, only=None, lo: str | None = None, hi: str | None = None) -> tuple[dict, list]:
        """(stations, [(id, rows)]) of all station zips in a folder, in parallel."""
        names = self.folder(path)
        st = self.stations(path, names)
        todo = [n for n in names if n.endswith(".zip") and station_of(n) and (only is None or only(n))]

        def one(n):
            f = self.cache / path / n if self.cache else None
            if f is not None and f.is_file():
                data = f.read_bytes()
            else:
                r = self.http.get(f"{self.url}/{path}/{n}")
                if r.status_code != 200:
                    return station_of(n), []
                data = r.content
                if f is not None:
                    f.parent.mkdir(parents=True, exist_ok=True)
                    tmp = f.with_suffix(".part")
                    tmp.write_bytes(data)
                    tmp.replace(f)
            try:
                return station_of(n), parse_product(data, lo, hi)
            except (zipfile.BadZipFile, KeyError, ValueError) as exc:
                log.warning("DWD %s/%s: %s", path, n, exc)
                return station_of(n), []
        with ThreadPoolExecutor(self.threads) as ex:
            return st, list(ex.map(one, todo))

    def row(self, st, sid, code, value):
        if sid not in st or value is None:
            return None
        lon, lat, z = st[sid]
        v = round_case(value, DECIMALS[code])
        if code in ("RR_1", "RR") and v < 0:
            v = 0.0
        return Row.from_values(f"DWD{sid}", lon, lat, z, v)

    # ---------------------------------------------------------------- live (10 min)
    def hourly(self, a: dt.datetime, b: dt.datetime, codes=HOURLY_CODES) -> dict:
        """Hours a..b from the 10-minute `now` files (today only)."""
        rows = defaultdict(list)
        for prod, cols in TEN.items():
            st, data = self.zips(f"10_minutes/{prod}/now")
            for sid, recs in data:
                per = defaultdict(dict)      # hour -> {minute stamp: rec}
                for r in recs:
                    t = stamp(r["MESS_DATUM"])
                    h = (t - dt.timedelta(minutes=1)).replace(minute=0) + dt.timedelta(hours=1)
                    if a <= h <= b:
                        per[h][t] = r
                for h, recs_h in per.items():
                    at = recs_h.get(h)
                    full = len(recs_h) == 6
                    vals = {}
                    if prod == "air_temperature" and at:
                        vals = {"TA": at.get("TT_10"), "UU": at.get("RF_10")}
                    elif prod == "wind" and at:
                        vals = {"FF": at.get("FF_10"), "DD": at.get("DD_10")}
                    elif prod == "precipitation" and full:
                        xs = [x.get("RWS_10") for x in recs_h.values()]
                        vals = {"RR_1": sum(xs) if None not in xs else None}
                    elif prod == "extreme_temperature" and full:
                        tx = [x.get("TX_10") for x in recs_h.values()]
                        tn = [x.get("TN_10") for x in recs_h.values()]
                        vals = {"TAX_1": max(tx) if None not in tx else None,
                                "TAN_1": min(tn) if None not in tn else None}
                    elif prod == "extreme_wind" and full:
                        fx = [x.get("FX_10") for x in recs_h.values()]
                        vals = {"FG": max(fx) if None not in fx else None}
                    for code, v in vals.items():
                        if code in codes and (rw := self.row(st, sid, code, v)):
                            rows[(code, h)].append(rw)
        return self._write_hourly(rows)

    # ---------------------------------------------------------------- hourly products
    def hourly_products(self, a: dt.datetime, b: dt.datetime, period: str = "recent",
                        codes=("TA", "UU", "PR", "FF", "DD", "RR_1"), only=None) -> dict:
        """Hours a..b from hourly/<product>/<period> (recent: catch-up; historical: back-fill). Values are
        kept as plain numbers and written after each product (a year of hourly RR is ~13 M values)."""
        summary = {}
        for prod, cols in HOURLY.items():
            want = {c: k for c, k in cols.items() if k in codes}
            if not want:
                continue
            st, data = self.zips(f"hourly/{prod}/{period}", only=only, lo=f"{a:%Y%m%d%H}", hi=f"{b:%Y%m%d%H}")
            vals = defaultdict(dict)          # (code, hour) -> {sid: value}
            for sid, recs in data:
                if sid not in st:
                    continue
                for r in recs:
                    t = stamp(r["MESS_DATUM"])
                    if a <= t <= b:
                        for col, code in want.items():
                            v = r.get(col)
                            if v is not None:
                                vals[(code, t)][sid] = v
            del data
            for (code, t), by in sorted(vals.items()):
                rr = [self.row(st, sid, code, v) for sid, v in by.items()]
                path = hourly_path(self.cfg, self.stream, code, t)
                summary[str(path)] = (len(rr), update_station_file(path, rr))
        return summary

    # ---------------------------------------------------------------- daily
    def daily(self, d0: dt.date, d1: dt.date, period: str = "recent", codes=DAILY_CODES, only=None) -> dict:
        """CASE days d0..d1: RR (D+1 <- RS/RSK of D) and TAM (TMK)."""
        rows = defaultdict(dict)       # (code, day) -> {sid: Row}
        if "RR" in codes:
            st, data = self.zips(f"daily/more_precip/{period}", only=only,
                                 lo=f"{d0 - dt.timedelta(days=1):%Y%m%d}", hi=f"{d1:%Y%m%d}")
            for sid, recs in data:
                for r in recs:
                    day = stamp(r["MESS_DATUM"]).date() + dt.timedelta(days=1)
                    if d0 <= day <= d1 and (rw := self.row(st, sid, "RR", r.get("RS"))):
                        rows[("RR", day)][rw.sourceId] = rw
        st, data = self.zips(f"daily/kl/{period}", only=only,
                             lo=f"{d0 - dt.timedelta(days=1):%Y%m%d}", hi=f"{d1:%Y%m%d}")
        for sid, recs in data:
            for r in recs:
                t = stamp(r["MESS_DATUM"]).date()
                if "TAM" in codes and d0 <= t <= d1 and (rw := self.row(st, sid, "TAM", r.get("TMK"))):
                    rows[("TAM", t)][rw.sourceId] = rw
                day = t + dt.timedelta(days=1)
                if "RR" in codes and d0 <= day <= d1 and (rw := self.row(st, sid, "RR", r.get("RSK"))):
                    rows[("RR", day)].setdefault(rw.sourceId, rw)     # RS first, RSK where RS is missing
        summary = {}
        for (code, day), rr in sorted(rows.items()):
            if rr:
                path = daily_path(self.cfg, self.stream, code, day)
                summary[str(path)] = (len(rr), update_station_file(path, list(rr.values())))
        return summary

    def _write_hourly(self, rows: dict) -> dict:
        summary = {}
        for (code, when), rr in sorted(rows.items()):
            rr = list({r.sourceId: r for r in rr}.values())
            if rr:
                path = hourly_path(self.cfg, self.stream, code, when)
                summary[str(path)] = (len(rr), update_station_file(path, rr))
        return summary


def historical_overlaps(name: str, y0: int, y1: int) -> bool:
    """historical zip names end _<from YYYYMMDD>_<to YYYYMMDD>_hist.zip: keep those touching y0..y1."""
    m = re.search(r"_(\d{8})_(\d{8})_hist\.zip$", name)
    if not m:
        return True
    return int(m.group(1)[:4]) <= y1 and int(m.group(2)[:4]) >= y0
