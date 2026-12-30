"""Italy: ItaliaMeteo / MeteoHub observations (new in CASE v3, decided 29 Dec 2026; step 0 the same day).

API (https://meteohub.agenziaitaliameteo.it, project doc case_v3_eu_design.md):
    GET /api/observations?networks=<net>&q=reftime: >=YYYY-MM-DD HH:MM,<=YYYY-MM-DD HH:MM;license:CCBY_COMPLIANT
    (no space after `license:`; networks = the OBS dataset ids; every network is CC BY compliant).
    Reply: {"data": [{"stat": {"lat", "lon", "net", "details": [{"var": "B01019", "val": name}, ...]},
                      "prod": [{"var": "B12101", "lev": "103,2000,0,0", "trange": "254,0,0",
                                "val": [{"val": 281.95, "ref": "2026-12-28T12:00:00", "rel": 1}, ...]}]}]}
    10-minute values in SI units (K, Pa, m/s, kg m-2). The last 10 days need no login; older data need
    `Authorization: Bearer <token>` from POST /auth/login {"username", "password"} (credentials file
    [italiameteo] credentials, chmod 600, two lines username=... / password=...; never logged).

CASE v3 elements (time convention of decision D, hour H = the period (H-1, H]):
    TA    B12101 instantaneous (trange 254) at H:00, K -> degC
    UU    B13003 instantaneous at H:00, %
    PR    B10051 (pressure reduced to sea level) instantaneous at H:00, Pa -> hPa; in Dec 2026 the
          networks send only station pressure (B10004), so no PR is written (CASE PR = sea level)
    FF/DD B11002 / B11001 at H:00 (instantaneous or the 10-min mean ending at H:00)
    FG    B11041 maximum (trange 2) over (H-1, H]: periods must cover the whole hour
    RR_1  B13011 accumulation (trange 1) over (H-1, H]: periods must cover the whole hour
    Values with rel == 0 (not reliable) are dropped.
Station id `IT<network>_<lat*1e4>_<lon*1e4>` (the API gives no station id); elevation from the station
details (B07030) when given, else the DEM. Daily values: window files from the hourly files ([aggregate]).
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import stat
import time
from collections import defaultdict
from pathlib import Path

import requests

from ..names import hourly_path
from ..stationfile import Row, update_station_file
from .frost import round_case

log = logging.getLogger("feedcase.italiameteo")

BASE = "https://meteohub.agenziaitaliameteo.it"
NETWORKS = ["dpcn-basilicata", "dpcn-bolzanoboze", "dpcn-calabria", "dpcn-campania", "dpcn-lazio",
            "dpcn-liguria", "dpcn-lombardia", "dpcn-marche", "dpcn-molise", "dpcn-piemonte", "dpcn-puglia",
            "dpcn-sardegna", "dpcn-sicilia", "dpcn-umbria", "dpcn-veneto", "agrmet", "claster", "locali",
            "simnbo", "simnpr", "spdsra", "urbane", "open-trentino", "mnw", "arpafvg", "sir-toscana"]
# CASE code -> (BUFR variable, kind, scale, offset, decimals); kind: inst | max | sum
ELEMENTS = {"TA": ("B12101", "inst", 1.0, -273.15, 1), "UU": ("B13003", "inst", 1.0, 0.0, 0),
            "PR": ("B10051", "inst", 0.01, 0.0, 1), "FF": ("B11002", "inst", 1.0, 0.0, 1),
            "DD": ("B11001", "inst", 1.0, 0.0, 0), "FG": ("B11041", "max", 1.0, 0.0, 1),
            "RR_1": ("B13011", "sum", 1.0, 0.0, 1)}
ARCHIVE_DAYS = 9          # anonymous access covers the last 10 days; older -> login


class ItaliaMeteoError(RuntimeError):
    pass


def read_credentials(path) -> tuple[str, str]:
    p = Path(os.path.expanduser(str(path)))
    if stat.S_IMODE(p.stat().st_mode) & 0o077:
        raise ItaliaMeteoError(f"{p} must be chmod 600")
    kv = {}
    for line in p.read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    if not kv.get("username") or not kv.get("password"):
        raise ItaliaMeteoError(f"{p}: needs username= and password= lines")
    return kv["username"], kv["password"]


class Bearer(requests.auth.AuthBase):
    def __init__(self, token: str):
        self.token = token

    def __call__(self, r):
        r.headers["Authorization"] = f"Bearer {self.token}"
        return r


def station_id(net: str, lat: float, lon: float) -> str:
    return f"IT{net}_{round(lat * 1e4)}_{round(lon * 1e4)}"


def _period(trange: str) -> tuple[int, int]:
    """(type, seconds) from "254,0,0" / "1,0,3600"."""
    parts = [int(float(x)) for x in str(trange).split(",")[:3]]
    while len(parts) < 3:
        parts.append(0)
    return parts[0], parts[2]


def _t(ref: str) -> dt.datetime:
    return dt.datetime.strptime(ref[:19], "%Y-%m-%dT%H:%M:%S")


class ItaliaMeteo:
    stream = "italiameteo"

    def __init__(self, cfg, http, dem=None, sleep=time.sleep):
        self.cfg, self.http, self.dem, self.sleep = cfg, http, dem, sleep
        self.url = cfg.get("italiameteo", "url", BASE).rstrip("/")
        self.networks = list(cfg.get("italiameteo", "networks", NETWORKS))
        self.license = cfg.get("italiameteo", "license", "CCBY_COMPLIANT")
        self.pause = float(cfg.get("italiameteo", "pause_seconds", 0.0))
        self.logged_in = False
        self._z = {}

    # ---------------------------------------------------------------- access
    def login(self):
        """Token for the archive (older than ~10 days); the password stays in this function."""
        if self.logged_in:
            return
        user, pw = read_credentials(self.cfg.get("italiameteo", "credentials",
                                                 "~/.config/case3/italiameteo.cfg"))
        session = getattr(self.http, "session", None) or requests.Session()
        r = session.post(f"{self.url}/auth/login", json={"username": user, "password": pw}, timeout=60)
        del pw
        if r.status_code != 200:
            raise ItaliaMeteoError(f"login failed: HTTP {r.status_code} {r.text[:200]!r}")
        tok = r.json()
        tok = tok if isinstance(tok, str) else (tok or {}).get("token")
        if not tok:
            raise ItaliaMeteoError("login: no token in the reply")
        self.http.auth = Bearer(tok)
        self.logged_in = True

    def fetch(self, net: str, a: dt.datetime, b: dt.datetime) -> list[dict]:
        q = f"reftime: >={a:%Y-%m-%d %H:%M},<={b:%Y-%m-%d %H:%M};license:{self.license}"
        r = self.http.get(f"{self.url}/api/observations", params={"networks": net, "q": q})
        if self.pause:
            self.sleep(self.pause)
        if r.status_code == 404:
            return []
        d = r.json()
        return d.get("data", []) if isinstance(d, dict) else []

    def z(self, sid, lat, lon, details) -> float | None:
        if sid not in self._z:
            z = None
            for x in details or []:
                if x.get("var") == "B07030" and x.get("val") is not None:
                    try:
                        z = float(x["val"])
                    except (TypeError, ValueError):
                        z = None
            if z is None and self.dem is not None:
                z = self.dem.elevation(float(lat), float(lon))
            self._z[sid] = z
        return self._z[sid]

    # ---------------------------------------------------------------- hourly
    def hourly(self, a: dt.datetime, b: dt.datetime, codes=tuple(ELEMENTS),
               now: dt.datetime | None = None) -> dict:
        """Hours a..b (UTC, H = period (H-1, H]); one request per network (and per day for long spans)."""
        now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        if a < now - dt.timedelta(days=ARCHIVE_DAYS):
            self.login()
        rows = defaultdict(list)
        # from H-1:01: sums/maxima of hour a may come as 1-, 5-, 10-, 30- or 60-min periods
        q0 = a - dt.timedelta(minutes=59)
        for net in self.networks:
            s = q0
            while s <= b:
                e = min(b, s + dt.timedelta(hours=24) - dt.timedelta(minutes=1))
                for st in self.fetch(net, s, e):
                    self._station(st, net, a, b, codes, rows)
                s = e + dt.timedelta(minutes=1)
        return self._write(rows)

    def _station(self, st: dict, net: str, a, b, codes, rows):
        info = st.get("stat") or {}
        lat, lon = info.get("lat"), info.get("lon")
        if lat is None or lon is None:
            return
        sid = station_id(info.get("net") or net, float(lat), float(lon))
        byvar = defaultdict(list)
        for p in st.get("prod") or []:
            typ, sec = _period(p.get("trange", "254,0,0"))
            for v in p.get("val") or []:
                if v.get("rel", 1) == 0 or v.get("val") is None:
                    continue
                byvar[p.get("var")].append((_t(v["ref"]), typ, sec, float(v["val"])))
        for code in codes:
            var, kind, scale, off, dec = ELEMENTS[code]
            obs = byvar.get(var)
            if not obs:
                continue
            for h, x in self._hourly_values(obs, kind, a, b).items():
                v = round_case(x * scale + off, dec)
                if code == "RR_1" and v < 0:
                    v = 0.0
                rows[(code, h)].append(Row.from_values(sid, round(float(lon), 5), round(float(lat), 5),
                                                       self.z(sid, lat, lon, info.get("details")), v))

    @staticmethod
    def _hourly_values(obs, kind, a, b) -> dict:
        out = {}
        if kind == "inst":
            for t, typ, sec, x in obs:
                if t.minute == 0 and a <= t <= b and typ in (254, 0, 200) and sec <= 600:
                    out.setdefault(t, x)          # instantaneous / 10-min mean ending at H:00
            return out
        want = 2 if kind == "max" else 1
        per = defaultdict(dict)
        for t, typ, sec, x in obs:
            if typ != want or sec <= 0 or sec > 3600:
                continue
            h = (t - dt.timedelta(seconds=1)).replace(minute=0, second=0) + dt.timedelta(hours=1)
            if a <= h <= b and (t - dt.timedelta(seconds=sec)) >= h - dt.timedelta(hours=1):
                per[h][(t, sec)] = x
        for h, vals in per.items():
            # coverage: values of one period length must tile the hour (one 3600 s value, or six
            # 600 s values, ...); the longest complete period length is used
            bysec = defaultdict(list)
            for (_, sec), x in vals.items():
                bysec[sec].append(x)
            for sec in sorted(bysec, reverse=True):
                if len(bysec[sec]) * sec == 3600:
                    xs = bysec[sec]
                    out[h] = max(xs) if kind == "max" else sum(xs)
                    break
        return out

    def _write(self, rows: dict) -> dict:
        summary = {}
        for (code, when), rr in sorted(rows.items()):
            rr = list({r.sourceId: r for r in rr}.values())
            if rr:
                path = hourly_path(self.cfg, self.stream, code, when)
                summary[str(path)] = (len(rr), update_station_file(path, rr))
        return summary
