"""France: Meteo-France (new in CASE v3, decided 31 Dec 2026; project doc case_v3_france_design.md).

Live: Package Observations API v2 (free key, file [mf] credentials with apikey = "..."), one request per hour of
data with all stations (~1740 in mainland France and Corsica), values 2-3 minutes after the hour, last 24 h only.
Units K, Pa, m/s. Hour H, stamp = end of the period:
    TA = t, UU = u, PR = pmer (sea level), FF = ff, DD = dd (10-min mean), FG = raf (3-s gust, Meteo-France's reference
    since 16 June 2026 = FXI3S of the archive), RR_1 = rr1, TAX_1 / TAN_1 = tx / tn (extremes within the hour).
Archive: "Donnees climatologiques de base" on data.gouv.fr (no key), csv.gz per department and period, hourly and
daily, main and complementary stations; the files are found through the data.gouv.fr API because the period in
their names changes every January. Quality code 2 (doubtful) is left out.
Daily values, converted to the CASE day definitions (period check 31 Dec 2026, 4 departments x 60 days):
    RR of D+1 = RR of D (06->06, dated by the start day); TAN of D = TN of D (18->18, end day); TAM of D = TM of D
    (hours 01..00); TAXRR of D+1 = TX of D (06->06, start day; never TAX, which is 18->18 and comes from TAX_1).
Station id `MF<8-digit number>`, mainland France and Corsica.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import logging
import re
import shutil
from collections import defaultdict
from pathlib import Path

from ..config import ConfigError
from ..names import daily_path, hourly_path
from ..stationfile import Row, update_station_file
from .frost import round_case

log = logging.getLogger("feedcase.meteofrance")

API = "https://public-api.meteofrance.fr/public/DPPaquetObs/v2"
GOUV = "https://www.data.gouv.fr/api/1/datasets"
BBOX = (-5.5, 41.0, 10.0, 51.5)
SETS = {"hourly": ("donnees-climatologiques-de-base-horaires",
                   "donnees-climatologiques-de-base-horaires-stations-complementaires"),
        "daily": ("donnees-climatologiques-de-base-quotidiennes",
                  "donnees-climatologiques-de-base-quotidiennes-stations-complementaires")}
DECIMALS = {"TA": 1, "UU": 0, "PR": 1, "FF": 1, "DD": 0, "FG": 1, "RR_1": 1, "TAX_1": 1, "TAN_1": 1,
            "RR": 1, "TAN": 1, "TAM": 1, "TAXRR": 1}
KELVIN, PASCAL = (lambda x: x - 273.15), (lambda x: x / 100)
SAME = (lambda x: x)
# CASE code -> (live field, conversion, archive column)
HOURLY = {"TA": ("t", KELVIN, "T"), "UU": ("u", SAME, "U"), "PR": ("pmer", PASCAL, "PMER"), "FF": ("ff", SAME, "FF"),
          "DD": ("dd", SAME, "DD"), "FG": ("raf", SAME, "FXI3S"), "RR_1": ("rr1", SAME, "RR1"),
          "TAX_1": ("tx", KELVIN, "TX"), "TAN_1": ("tn", KELVIN, "TN")}
# CASE code -> (archive column, days added to its date)
DAILY = {"RR": ("RR", 1), "TAN": ("TN", 0), "TAM": ("TM", 0), "TAXRR": ("TX", 1)}
HOURLY_CODES, DAILY_CODES = tuple(HOURLY), tuple(DAILY)
COLUMNS = {"hourly": [v[2] for v in HOURLY.values()], "daily": [v[0] for v in DAILY.values()]}
STAMP = {"hourly": "AAAAMMJJHH", "daily": "AAAAMMJJ"}
BAD_QUALITY = "2"


def number(text) -> float | None:
    try:
        x = float(text)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def station_id(text) -> str | None:
    """8-digit station number (some sources drop the leading zero)."""
    s = str(text or "").strip()
    return s.zfill(8) if s.isdigit() and len(s) <= 8 else None


def period_of(title: str) -> tuple[str, int, int, str] | None:
    """(department, first year, last year, period) from e.g. QUOT_departement_01_periode_1950-2024_RR-T-Vent."""
    m = re.search(r"departement_(\w+?)_periode_(avant-\d{4}|\d{4}-\d{4})", title or "")
    if not m:
        return None
    years = [int(y) for y in re.findall(r"\d{4}", m.group(2))]
    return m.group(1), (0 if m.group(2).startswith("avant") else years[0]), years[-1], m.group(2)


def wanted_department(dep: str) -> bool:
    return not dep.startswith(("97", "98"))            # overseas


def read_rows(data: bytes, kind: str, lo: str = "", hi: str = "9"):
    """Rows of an archive csv.gz with lo <= stamp <= hi (text): (id, lon, lat, z, stamp, [values]) with the columns
    COLUMNS[kind]; values with quality code 2 are None. Read as a stream (a department has up to ~1 GB of text)."""
    with gzip.open(io.BytesIO(data), "rt", encoding="utf-8", errors="replace", newline="") as f:
        head = [c.strip().lstrip("\ufeff") for c in f.readline().rstrip("\r\n").split(";")]
        ix = {c: i for i, c in enumerate(head)}
        need = ["NUM_POSTE", "LAT", "LON", "ALTI", STAMP[kind]]
        missing = [c for c in need + COLUMNS[kind] if c not in ix]
        if missing:
            raise ValueError(f"columns missing: {' '.join(missing)}")
        i_id, i_lat, i_lon, i_z, i_t = (ix[c] for c in need)
        cols = [(ix[c], ix.get("Q" + c)) for c in COLUMNS[kind]]
        for line in f:
            head_part = line.split(";", i_t + 1)       # cheap: most lines are outside the span
            if len(head_part) <= i_t or not lo <= head_part[i_t].strip() <= hi:
                continue
            v = line.rstrip("\r\n").split(";")
            if len(v) != len(head):
                continue
            sid = station_id(v[i_id])
            if sid is None:
                continue
            vals = [None if q is not None and v[q].strip() == BAD_QUALITY else number(v[c]) for c, q in cols]
            if any(x is not None for x in vals):
                yield sid, number(v[i_lon]), number(v[i_lat]), number(v[i_z]), v[i_t].strip(), vals


class MeteoFrance:
    stream = "mf"

    def __init__(self, cfg, http, dem=None, api_http=None):
        self.cfg, self.http, self.dem, self.api_http = cfg, http, dem, api_http
        self.api = cfg.get("mf", "api_url", API).rstrip("/")
        self.gouv = cfg.get("mf", "archive_url", GOUV).rstrip("/")
        self.bbox = cfg.get("mf", "bbox", list(BBOX))
        self._list = None
        self._files = {}

    # ---------------------------------------------------------------- common
    def inside(self, lon, lat) -> bool:
        b = self.bbox
        return lon is not None and lat is not None and b[0] <= lon <= b[2] and b[1] <= lat <= b[3]

    def row(self, sid, pos, code, value) -> Row | None:
        if value is None:
            return None
        lon, lat, z = pos
        if z is None and self.dem is not None:
            z = self.dem.elevation(lat, lon)
        v = round_case(value, DECIMALS[code])
        if code in ("RR_1", "RR") and v < 0:           # -0.1 occurs in the live data
            v = 0.0
        return Row.from_values(f"MF{sid}", lon, lat, z, v)

    def _write(self, values: dict, pos: dict, path_of) -> dict:
        """values {(code, when): {station: value}} -> station files; empty groups write nothing."""
        summary = {}
        for (code, when), by in sorted(values.items()):
            rows = [r for sid, v in by.items() if (r := self.row(sid, pos[sid], code, v))]
            if rows:
                path = path_of(self.cfg, self.stream, code, when)
                summary[str(path)] = (len(rows), update_station_file(path, rows))
        return summary

    # ---------------------------------------------------------------- live API
    def _api(self, path: str, params: dict | None = None, encoding: str = "utf-8") -> list[dict]:
        if self.api_http is None:
            raise ConfigError(f'Meteo-France API key missing: apikey = "..." in {self.cfg.get("mf", "credentials")}')
        r = self.api_http.get(f"{self.api}/{path}", params=params)
        if r.status_code != 200:
            return []
        return list(csv.DictReader(io.StringIO(r.content.decode(encoding, "replace")), delimiter=";"))

    def stations(self) -> dict[str, tuple]:
        """id -> (lon, lat, z) from the station list of the API."""
        if self._list is None:
            self._list = {}
            for r in self._api("liste-stations", encoding="latin-1"):
                sid = station_id(r.get("Id_station"))
                if sid:
                    self._list[sid] = (number(r.get("Longitude")), number(r.get("Latitude")), number(r.get("Altitude")))
        return self._list

    def hourly(self, a: dt.datetime, b: dt.datetime, codes=HOURLY_CODES) -> dict:
        """Hours a..b from the live API (it refuses hours more than 24 h back)."""
        known = self.stations()
        summary, h = {}, a
        while h <= b:
            values, pos = defaultdict(dict), {}
            rows = self._api("paquet/stations/horaire", {"date": f"{h:%Y-%m-%dT%H}:00:00Z", "format": "csv"})
            if not rows and h < b:                     # only the newest hour may still be empty
                log.warning("mf %s: reply without stations", f"{h:%Y-%m-%dT%H}")
            for r in rows:
                sid = station_id(r.get("geo_id_insee"))
                if sid is None or not (r.get("validity_time") or "").startswith(f"{h:%Y-%m-%dT%H}:00"):
                    continue
                p = known.get(sid) or (number(r.get("lon")), number(r.get("lat")), None)
                if not self.inside(p[0], p[1]):
                    continue
                pos[sid] = p
                for code in codes:
                    field, conv, _ = HOURLY[code]
                    x = number(r.get(field))
                    if x is not None:
                        values[(code, h)][sid] = conv(x)
            if rows:
                absent = [HOURLY[c][0] for c in codes if HOURLY[c][0] not in rows[0]]
                if absent:                             # v2 renamed the gust fields once: say it, do not hide it
                    log.warning("mf: fields not in the reply: %s", " ".join(absent))
            summary.update(self._write(values, pos, hourly_path))
            h += dt.timedelta(hours=1)
        return summary

    # ---------------------------------------------------------------- archive (data.gouv.fr)
    def files(self, kind: str) -> list[dict]:
        """Archive files (mainland and Corsica): department, years y0..y1, period, url, modification time."""
        if kind not in self._files:
            out = []
            for slug in SETS[kind]:
                r = self.http.get(f"{self.gouv}/{slug}/")
                if r.status_code != 200:
                    raise RuntimeError(f"data.gouv.fr has no data set {slug}")
                n = 0
                for x in r.json().get("resources") or []:
                    title = x.get("title") or ""
                    p = period_of(title)
                    if p is None or not wanted_department(p[0]) or (kind == "daily" and "RR-T-Vent" not in title):
                        continue
                    n += 1
                    out.append({"set": "compl" if "complementaires" in slug else "main", "dept": p[0], "y0": p[1],
                                "y1": p[2], "period": p[3], "title": title, "url": x.get("latest") or x["url"],
                                "modified": x.get("last_modified") or ""})
                if not n:
                    raise RuntimeError(f"data.gouv.fr {slug}: no file names understood")
            self._files[kind] = out
        return self._files[kind]

    def _get(self, f: dict) -> bytes:
        r = self.http.get(f["url"])
        if r.status_code != 200:
            raise RuntimeError(f"{f['title']}: HTTP {r.status_code}")
        return r.content

    def recent_files(self, kind: str, y0: int) -> list[dict]:
        """Files that may hold data from year y0 on: also the newest one of each department, whatever its name says."""
        fs = self.files(kind)
        last = {}
        for f in fs:
            k = (f["set"], f["dept"])
            last[k] = max(last.get(k, 0), f["y1"])
        return [f for f in fs if f["y1"] >= y0 or f["y1"] == last[(f["set"], f["dept"])]]

    def _collect(self, rows, kind, codes, lo, hi, values, pos):
        """Add archive rows to values {(code, CASE day or hour): {station: value}}."""
        order = COLUMNS[kind]
        table = {c: (HOURLY[c][2], 0) for c in codes} if kind == "hourly" else {c: DAILY[c] for c in codes}
        pick = [(c, order.index(col), shift) for c, (col, shift) in table.items()]
        fmt = "%Y%m%d%H" if kind == "hourly" else "%Y%m%d"
        times = {}
        for sid, lon, lat, z, stamp, vals in rows:
            if not self.inside(lon, lat):
                continue
            t = times.get(stamp)
            if t is None:
                t = dt.datetime.strptime(stamp, fmt)
                t = times[stamp] = t if kind == "hourly" else t.date()
            pos[sid] = (lon, lat, z)
            for code, i, shift in pick:
                if vals[i] is None:
                    continue
                when = t + dt.timedelta(days=shift) if shift else t
                if lo <= when <= hi:
                    values[(code, when)][sid] = vals[i]

    def _span(self, kind, lo, hi) -> tuple[str, str]:
        """Archive stamps (text) needed for the CASE hours/days lo..hi."""
        if kind == "hourly":
            return f"{lo:%Y%m%d%H}", f"{hi:%Y%m%d%H}"
        return f"{lo - dt.timedelta(days=1):%Y%m%d}", f"{hi:%Y%m%d}"

    def recent(self, kind: str, lo, hi, codes=None) -> dict:
        """The last days from the archive files in use now (refreshed once a day, ~07 UTC). kind hourly: hours
        lo..hi (1.1 GB to download); daily: CASE days lo..hi (43 MB). A file that fails is reported at the end."""
        codes = codes or (HOURLY_CODES if kind == "hourly" else DAILY_CODES)
        values, pos, failed = defaultdict(dict), {}, []
        s0, s1 = self._span(kind, lo, hi)
        files = self.recent_files(kind, int(s0[:4]))
        for f in files:
            try:
                self._collect(read_rows(self._get(f), kind, s0, s1), kind, codes, lo, hi, values, pos)
            except Exception as exc:                   # one department must not stop the others
                log.warning("mf %s: %s", f["title"], exc)
                failed.append(f["title"])
        summary = self._write(values, pos, hourly_path if kind == "hourly" else daily_path)
        if failed:
            log.error("mf %s: %d of %d files failed: %s", kind, len(failed), len(files), " ".join(failed[:10]))
            if len(failed) > len(files) // 10:
                raise RuntimeError(f"{len(failed)} of {len(files)} archive files failed")
        return summary

    # ---------------------------------------------------------------- history
    def _split(self, kind: str, period: str, cache: Path) -> Path:
        """Download all files of a period once and split them into one small file per month (hourly) or year
        (daily), only the columns used. A folder without `.part` in its name is complete."""
        group = [f for f in self.files(kind) if f["period"] == period]
        newest = max(f["modified"] for f in group)[:10].replace("-", "") or "0"
        done = cache / f"{kind}_{period}_{newest}"
        if done.is_dir():
            return done
        part = done.with_name(done.name + ".part")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(parents=True)
        out = {}
        n = 6 if kind == "hourly" else 4
        try:
            for k, f in enumerate(group, 1):
                for sid, lon, lat, z, stamp, vals in read_rows(self._get(f), kind):
                    if not self.inside(lon, lat):
                        continue
                    key = stamp[:n]
                    if key not in out:
                        out[key] = gzip.open(part / f"{key}.csv.gz", "wt", compresslevel=1, encoding="ascii")
                    out[key].write(";".join([sid, repr(lon), repr(lat), "" if z is None else repr(z), stamp]
                                            + ["" if v is None else repr(v) for v in vals]) + "\n")
                log.info("mf %s %s: %d of %d files read", kind, period, k, len(group))
        finally:
            for g in out.values():
                g.close()
        part.rename(done)
        return done

    def history(self, kind: str, lo, hi, cache: Path, codes=None) -> dict:
        """CASE hours or days lo..hi from the whole archive, month by month (hourly) or year by year (daily).
        Any failed download stops the run: a rerun starts again with the periods already split."""
        codes = codes or (HOURLY_CODES if kind == "hourly" else DAILY_CODES)
        s0, s1 = self._span(kind, lo, hi)
        periods = sorted({(f["y0"], f["y1"], f["period"]) for f in self.files(kind)
                          if f["y0"] <= int(s1[:4]) and f["y1"] >= int(s0[:4])})
        n = 6 if kind == "hourly" else 4
        parts = defaultdict(list)
        for _, _, period in periods:
            for p in self._split(kind, period, cache).glob("*.csv.gz"):
                if s0[:n] <= p.name[:n] <= s1[:n]:
                    parts[p.name[:n]].append(p)

        def rows(paths):
            for p in paths:
                with gzip.open(p, "rt", encoding="ascii") as f:
                    for line in f:
                        v = line.rstrip("\n").split(";")
                        if s0 <= v[4] <= s1:
                            yield v[0], float(v[1]), float(v[2]), number(v[3]), v[4], [number(x) for x in v[5:]]
        summary = {}
        for key in sorted(parts):                      # daily: 31 Dec of a year gives RR of 1 Jan: merged on writing
            values, pos = defaultdict(dict), {}
            self._collect(rows(parts[key]), kind, codes, lo, hi, values, pos)
            got = self._write(values, pos, hourly_path if kind == "hourly" else daily_path)
            log.info("mf history %s %s: %d files, %d station lines", kind, key, len(got), sum(k for k, _ in got.values()))
            summary.update(got)
        return summary


def make_meteofrance(cfg, http, dem=None) -> MeteoFrance:
    """With the API key from [mf] credentials (apikey = "..."), if the file exists; the archive needs no key."""
    from ..http import Http
    api_http = None
    cred = cfg.get("mf", "credentials")
    path = Path(cred).expanduser() if cred else None
    if path is not None and path.exists():
        m = re.search(r'^\s*apikey\s*=\s*"?([^"\s]+)"?\s*$', path.read_text(encoding="utf-8"), re.M)
        if m:
            api_http = Http.from_config(cfg)
            api_http.session.headers["apikey"] = m.group(1)
            api_http.session.max_redirects = 0         # the key must not follow a redirect to another host
    return MeteoFrance(cfg, http, dem, api_http)
