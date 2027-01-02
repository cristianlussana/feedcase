"""Operational cycles: one cron line -> one SGE job -> `feedcase cycle <name>`.

| cycle | Frost v1 | FMI | SMHI | then |
|---|---|---|---|---|
| hourly | hours H-2..H (instant requests) | hours H-2..H | latest-hour | aggregate the days touched |
| catchup | the last 72 h (24-h interval requests) | the last 72 h | latest-day per station (00 UTC run only) | aggregate |
| daily | daily D-2..D | daily D-3..D | official daily, latest-day (at 07, 12, 20 UTC) | — |
| dailylate | daily D-14..D-1 | daily D-14..D-1 | official daily, latest-months | compare with CASE v2 (D-1, D-7); delete old logs |
| monthly | — | — | — | monthly files of the previous and the current month (from the daily files) |

H = the current hour (UTC), D = today (UTC). A provider that fails does not stop the
others; the job exits with 1 if any step failed. Three lock groups (hourly+catchup,
daily+dailylate, monthly): a cycle whose group is busy logs "skipped" and stops (after waiting
`lock_wait_minutes`, set for the catch-up); a lock older
than `lock_stale_minutes` (job killed) is removed.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import socket
import time
from pathlib import Path

from .aggregate import aggregate_day, window_hours
from .config import Config, ConfigError
from .http import Http

log = logging.getLogger("feedcase.cycle")

CYCLES = ("hourly", "catchup", "daily", "dailylate", "monthly", "eu_hourly", "eu_catchup",
          "it_hourly", "it_catchup")
LOCK_GROUP = {"hourly": "hourly", "catchup": "hourly", "daily": "daily", "dailylate": "daily",
              "monthly": "monthly", "eu_hourly": "eu", "eu_catchup": "eu",
              "it_hourly": "it", "it_catchup": "it"}
# elements watched for the ALERT file (0 stations in `alert_runs` hourly runs in a row)
WATCH = {"frost": ("TA", "UU", "PR", "FF", "DD", "RR_1"),
         "fmi": ("TA", "UU", "PR", "FF", "DD", "RR_1"),
         "smhi": ("TA", "UU", "PR", "FF", "DD", "RR_1"),
         "dmi": ("TA", "UU", "PR", "FF", "DD", "RR_1")}
EU_WATCH = {"lt": ("TA", "UU", "RR_1"),
            "lv": ("TA", "UU", "PR", "FF", "DD", "RR_1"),
            "ee": ("TA", "RR_1"),
            "dwd": ("TA", "UU", "FF", "RR_1"),
            "mf": ("TA", "UU", "PR", "FF", "FG", "RR_1", "TAX_1"),
            "ukmo": ("TA", "UU", "FF", "RR_1"),
            "ea": ("RR_1",), "sepa": ("RR_1",),
            "imgw": ("TA", "UU", "FF", "RR_1"),
            "knmi": ("TA", "UU", "PR", "FF", "RR_1", "TAX_1")}
BALTIC = ("lt", "lv", "ee")
# Italy (ItaliaMeteo) has its own cycles it_hourly / it_catchup and lock group "it" (decided 29 Dec 2026)
IT_WATCH = {"italiameteo": ("TA", "RR_1")}
# One job per European country (decided 1 Jan 2027): cycle "eu_<stream>" (e.g. eu_dwd), own lock, log
# line, ALERT state and cron line, once a day in the night 18-06 UTC (Estonia, a snapshot source, hourly).
# It reads the last [cycle] eu_country_hours (48; per stream in eu_country_hours_by) plus the stream's
# catch-up (DWD recent and daily, France archive and daily, UK uploads and API, EA/SEPA daily).
# eu_hourly / eu_catchup / it_hourly / it_catchup stay for the change-over only.


def country_of(cfg: Config, name: str) -> str | None:
    """Stream of a country cycle name "eu_<stream>", if it is a European stream ([eu] table)."""
    if name in CYCLES or not name.startswith("eu_"):
        return None
    p = name[3:]
    return p if p in cfg.sections.get("eu", {}) and p in cfg.providers else None


class Busy(RuntimeError):
    pass


# ----------------------------------------------------------------- lock
class Lock:
    """Lock file of a cycle group. A busy lock raises Busy at once, or after `wait_minutes`
    (the catch-up waits for a slow hourly run instead of skipping, patch 0058)."""
    poll_seconds = 10

    def __init__(self, cfg: Config, group: str, stale_minutes: float, wait_minutes: float = 0):
        self.path = cfg.folder("run") / f"cycle_{group}.lock"
        self.stale = stale_minutes * 60
        self.wait = wait_minutes * 60

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        info = json.dumps({"host": socket.gethostname(), "pid": os.getpid(),
                           "start": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                           "job": os.environ.get("JOB_ID", "")})
        t0 = time.monotonic()
        removed = waiting = False
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                    holder = self.path.read_text().strip()
                except FileNotFoundError:                # released just now: try again
                    continue
                if age > self.stale and not removed:
                    log.warning("stale lock %s (%.0f min old: %s) removed", self.path, age / 60, holder)
                    self.path.unlink(missing_ok=True)
                    removed = True
                    continue
                left = self.wait - (time.monotonic() - t0)
                if left <= 0:
                    raise Busy(f"{self.path} held: {holder}")
                if not waiting:
                    log.info("lock %s busy (%s): waiting up to %.0f min", self.path, holder, self.wait / 60)
                    waiting = True
                time.sleep(min(self.poll_seconds, left))
                continue
            with os.fdopen(fd, "w") as f:
                f.write(info + "\n")
            if waiting:
                log.info("lock %s free after %.0f s", self.path, time.monotonic() - t0)
            return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


# ----------------------------------------------------------------- providers
def make_http(cfg: Config, provider: str) -> Http:
    auth = None
    if provider == "frost":
        from .providers.frost import FrostError, read_credentials
        cred = cfg.get("frost", "credentials")
        try:
            auth = read_credentials(cred)
        except (OSError, FrostError) as exc:
            raise ConfigError(f"Frost v1 credentials ({cred}): {exc}") from exc
    return Http.from_config(cfg, auth=auth)


def make_fmi(cfg: Config, http: Http):
    from .providers.fmi import Fmi
    dem = None
    demfile = cfg.get("dem", "file")
    if demfile and Path(demfile).exists():
        from .dem import Dem
        dem = Dem(demfile, float(cfg.get("dem", "max_km", 2.0)))
    return Fmi(cfg, http, dem)


# ----------------------------------------------------------------- aggregation
def make_dem(cfg: Config):
    """The MEPS DEM; outside its domain the global one ([dem] file_global), if there."""
    from .dem import Dem, DemChain, DemLatLon
    km = float(cfg.get("dem", "max_km", 2.0))
    dems = [cls(f, km) for cls, f in ((Dem, cfg.get("dem", "file")), (DemLatLon, cfg.get("dem", "file_global")))
            if f and Path(f).exists()]
    if not dems:
        return None
    return dems[0] if len(dems) == 1 else DemChain(*dems)


def make_pws(cfg: Config):
    """PWS stream (local MET Nordic station files, no downloads); DEM for missing elevations."""
    from .pws import Pws
    dem = None
    demfile = cfg.get("dem", "file")
    if demfile and Path(demfile).exists():
        from .dem import Dem
        dem = Dem(demfile, float(cfg.get("dem", "max_km", 2.0)))
    return Pws(cfg, dem)


def days_touched(hours, end_hour: int) -> set[dt.date]:
    """Days whose window (end_hour) contains one of the hours."""
    out = set()
    for h in hours:
        for d in (h.date() - dt.timedelta(days=1), h.date(), h.date() + dt.timedelta(days=1)):
            if h in window_hours(d, end_hour):
                out.add(d)
    return out


def aggregate_hours(cfg: Config, provider: str, hours) -> int:
    n = 0
    for prod in cfg.daily_products(provider):
        for d in sorted(days_touched(hours, prod.end_hour)):
            aggregate_day(cfg, prod, d)
            n += 1
    return n


# ----------------------------------------------------------------- cycle
class Cycle:
    def __init__(self, cfg: Config, name: str, now: dt.datetime | None = None, factories=None):
        self.country = country_of(cfg, name)
        if name not in CYCLES and self.country is None:
            raise ConfigError(f"unknown cycle {name!r} (one of {', '.join(CYCLES)}, or eu_<stream> "
                              f"for a stream of the [eu] table)")
        self.cfg = cfg
        self.name = name
        now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        self.now = now
        self.H = now.replace(minute=0, second=0, microsecond=0)
        self.D = now.date()
        self.opt = lambda key, default: cfg.get("cycle", key, default)
        # factories(provider, cfg) -> provider object (tests replace them)
        self.factories = factories or {}
        self.results = []          # (provider, step, status, requests, retries, files, stations, seconds)
        self.t0 = time.monotonic()  # start of the job (before the wait for the lock): time limit of Frost
        self.catchup_h = None      # country jobs: hours back, longer after a gap (run_country)

    def provider(self, name: str):
        if name in self.factories:
            return self.factories[name](self.cfg)
        if name == "pws":
            return make_pws(self.cfg)
        http = make_http(self.cfg, name)
        if name == "dwd":
            from .providers.dwd import Dwd
            return Dwd(self.cfg, http)
        if name == "mf":
            from .providers.meteofrance import make_meteofrance
            return make_meteofrance(self.cfg, http, make_dem(self.cfg))
        if name == "ukmo":
            from .providers.ukmo import make_ukmo
            return make_ukmo(self.cfg, http, make_dem(self.cfg))
        if name in ("ea", "sepa"):
            from .providers.ukrain import make_ukrain
            return make_ukrain(name, self.cfg, http, make_dem(self.cfg))
        if name == "imgw":
            from .providers.imgw import make_imgw
            return make_imgw(self.cfg, http, make_dem(self.cfg))
        if name == "knmi":
            from .providers.knmi import make_knmi
            return make_knmi(self.cfg, http, make_dem(self.cfg))
        if name == "italiameteo":
            from .providers.italiameteo import ItaliaMeteo
            return ItaliaMeteo(self.cfg, http, make_dem(self.cfg))
        if name in BALTIC:
            from .providers.baltic import make_baltic
            return make_baltic(name, self.cfg, http, make_dem(self.cfg))
        if name == "frost":
            from .providers.frost import Frost
            limit = float(self.opt("frost_max_minutes", 0))
            if limit:                          # minutes after the start of the job
                http.set_deadline(limit * 60 - (time.monotonic() - self.t0))
            return Frost(self.cfg, http)
        if name == "fmi":
            return make_fmi(self.cfg, http)
        if name == "dmi":
            from .providers.dmi import Dmi
            return Dmi(self.cfg, http)
        from .providers.smhi import Smhi
        return Smhi(self.cfg, http)

    def step(self, provider: str, label: str, fn) -> dict:
        t0 = time.monotonic()
        obj = None
        try:
            obj = self.provider(provider)
            summary = fn(obj) or {}
            status = "ok"
        except Exception as exc:                       # one provider must not stop the others
            log.exception("%s %s %s failed: %s", self.name, provider, label, exc)
            summary, status = dict(getattr(obj, "done", None) or {}), "FAIL"     # what was written before
        http = getattr(obj, "http", None)
        used = [h for h in (http, getattr(obj, "api_http", None)) if h]      # api_http: with a key (ukmo, mf)
        req = sum(getattr(h, "requests", 0) for h in used)
        ret = sum(getattr(h, "retried", 0) for h in used)
        stations = sum(n for n, _ in summary.values())
        self.results.append((provider, label, status, req, ret, len(summary), stations,
                             round(time.monotonic() - t0)))
        log.info("%s %s %s: %s, %d requests, %d retries, %d files, %d station lines, %.0f s",
                 self.name, provider, label, status, req, ret, len(summary), stations,
                 time.monotonic() - t0)
        return summary

    # ------------------------------------------------------------- cycles
    def run(self) -> int:
        if self.country:
            self.run_country(self.country)
        else:
            getattr(self, f"run_{self.name}")()
        return 1 if any(r[2] != "ok" for r in self.results) else 0

    def _catchup_hours(self) -> int:
        return int(self.catchup_h or self.opt("eu_catchup_hours", 72))

    def _hours(self, n: int):
        return [self.H - dt.timedelta(hours=k) for k in range(n - 1, -1, -1)]

    def _hourly(self, nh: int, smhi_period: str | None):
        hours = self._hours(nh)
        a, b = hours[0], hours[-1]
        out = {}
        # Frost last (2 Jan 2027): a slow or hanging Frost must not stop the other three
        out["fmi"] = self.step("fmi", f"hourly {a:%Y-%m-%dT%H}..{b:%Y-%m-%dT%H}",
                               lambda p: p.hourly(a, b))
        if smhi_period == "latest-hour":
            out["smhi"] = self.step("smhi", "latest-hour", lambda p: p.latest_hour())
        elif smhi_period:
            out["smhi"] = self.step("smhi", smhi_period, lambda p: p.hourly_period(smhi_period))
        if "dmi" in self.cfg.providers:
            out["dmi"] = self.step("dmi", f"hourly {a:%Y-%m-%dT%H}..{b:%Y-%m-%dT%H}",
                                   lambda p: p.hourly(a, b))
        for prov, summary in out.items():
            self._aggregate(prov, summary)
        out["frost"] = self.step("frost", f"hourly {a:%Y-%m-%dT%H}..{b:%Y-%m-%dT%H}",
                                 lambda p: p.hourly(a, b))
        self._aggregate("frost", out["frost"])
        return out

    def _aggregate(self, prov: str, summary: dict):
        touched = {self._hour_of(path) for path in summary} - {None}
        t0 = time.monotonic()
        try:
            n = aggregate_hours(self.cfg, prov, touched)
            log.info("%s %s aggregation: %d product-days (%.0f s)", self.name, prov, n,
                     time.monotonic() - t0)
        except Exception as exc:
            log.exception("%s %s aggregation failed: %s", self.name, prov, exc)
            self.results.append((prov, "aggregation", "FAIL", 0, 0, 0, 0, 0))

    @staticmethod
    def _hour_of(path: str):
        stem = Path(path).stem
        try:
            return dt.datetime.strptime(stem[-10:], "%Y%m%d%H")
        except ValueError:
            return None

    def _eu(self, nh: int, providers=None):
        """Lower-priority European streams ([cycle] eu_providers, default lt, lv, ee; Italy via
        it_hourly/it_catchup): own cycles, own lock groups ("eu", "it") and own cron lines, so
        they never delay the main runs."""
        hours = self._hours(nh)
        a, b = hours[0], hours[-1]
        out = {}
        for name in providers if providers is not None else self.opt("eu_providers", list(BALTIC)):
            if name not in self.cfg.providers:
                continue
            if name == "ea" and self.name == "eu_hourly" and self.now.minute < 30:   # whole days (~30 MB): once an hour
                continue
            a2 = a
            if name == "ea":     # the whole day is read anyway: late values of today's hours too
                a2 = min(a, dt.datetime.combine(self.D, dt.time(1)))
            if name == "lv":     # the operational file holds 48 h; the archive only by hand
                a2 = max(a, self.H - dt.timedelta(hours=int(self.cfg.get("lv", "oper_hours", 47)) - 1))
            if name == "ukmo":   # the value of H:00 is in a file that comes at about H+2 h
                a2 = min(a, self.H - dt.timedelta(hours=int(self.opt("ukmo_hourly_hours", 5)) - 1))
            out[name] = self.step(name, f"hourly {a2:%Y-%m-%dT%H}..{b:%Y-%m-%dT%H}",
                                  lambda p, a2=a2: p.hourly(a2, b))
        for prov, summary in out.items():
            touched = {self._hour_of(path) for path in summary} - {None}
            try:
                aggregate_hours(self.cfg, prov, touched)
            except Exception as exc:
                log.exception("%s %s aggregation failed: %s", self.name, prov, exc)
                self.results.append((prov, "aggregation", "FAIL", 0, 0, 0, 0, 0))
        return out

    def run_eu_hourly(self):
        out = self._eu(int(self.opt("eu_hourly_hours", 3)))
        self.alerts(out, watch=EU_WATCH, state_name="eu_hourly_counts.json")

    def run_eu_catchup(self):
        provs = [p for p in self.opt("eu_providers", list(BALTIC)) if p in self.cfg.providers]
        self._eu(int(self.opt("eu_catchup_hours", 72)), [p for p in provs if p not in ("ukmo", "ea", "sepa", "mf")])
        if "dwd" in provs:
            self._dwd_catchup()
        if "ukmo" in provs:
            self._ukmo_catchup()
        if "mf" in provs:
            self._mf_catchup()
        for p in ("ea", "sepa"):
            if p in provs:
                self._ukrain_catchup(p)

    def _ukrain_catchup(self, name: str):
        """UK rain gauges: the last 72 h (EA: live and archive with its quality flags) and the agency's own
        daily totals 09->09 of the last days (a day only after 10 UTC, when it is complete)."""
        nh = self._catchup_hours()
        a, b = self.H - dt.timedelta(hours=nh - 1), self.H
        out = self.step(name, f"catchup {a:%Y-%m-%dT%H}..{b:%Y-%m-%dT%H}",
                        lambda p: p.hourly(a, b, "both") if name == "ea" else p.hourly(a, b))
        d1 = self.D if self.now.hour >= 10 else self.D - dt.timedelta(days=1)
        d0 = d1 - dt.timedelta(days=max(int(self.opt("ukrain_daily_days", 10)), nh // 24 + 2) - 1)
        self.step(name, f"daily {d0}..{d1}", lambda p: p.daily(d0, d1))
        try:
            aggregate_hours(self.cfg, name, {self._hour_of(path) for path in out} - {None})
        except Exception as exc:
            log.exception("%s %s aggregation failed: %s", self.name, name, exc)
            self.results.append((name, "aggregation", "FAIL", 0, 0, 0, 0, 0))
        return out

    def _ukmo_catchup(self):
        """Met Office: station-hours of the files uploaded in the last 72 h (some come days late, so by
        upload time, not by observation time), then PR and FG from the DataHub API (~120 calls)."""
        since = self.now - dt.timedelta(hours=self._catchup_hours())
        out = self.step("ukmo", f"catchup uploaded since {since:%Y-%m-%dT%H}", lambda p: p.late(since))
        self.step("ukmo", "api PR FG", lambda p: p.api(self.now))
        try:
            aggregate_hours(self.cfg, "ukmo", {self._hour_of(path) for path in out} - {None})
        except Exception as exc:
            log.exception("%s ukmo aggregation failed: %s", self.name, exc)
            self.results.append(("ukmo", "aggregation", "FAIL", 0, 0, 0, 0, 0))
        return out

    def _mf_catchup(self):
        """France: the live API again as far back as it goes (H-23); once a day the official daily values
        (RR, TAN, TAM, TAXRR, refreshed ~07 UTC); every `mf_archive_every_days` days the hourly archive
        (1.1 GB): ~440 rain gauges the API lacks, corrections, and gaps longer than the API's 24 h."""
        a = self.H - dt.timedelta(hours=min(23, int(self.opt("eu_catchup_hours", 72)) - 1))
        out = dict(self.step("mf", f"hourly {a:%Y-%m-%dT%H}..{self.H:%Y-%m-%dT%H}", lambda p: p.hourly(a, self.H)))
        if self.country == "mf" or self.H.hour in self.opt("mf_archive_hours", [14]):
            d0 = self.D - dt.timedelta(days=int(self.opt("mf_daily_days", 10)))
            self.step("mf", f"daily archive {d0}..{self.D}", lambda p: p.recent("daily", d0, self.D))
            state = self.cfg.folder("run") / "mf_archive_last.txt"      # day of the last good hourly round
            try:
                age = (self.D - dt.date.fromisoformat(state.read_text().strip())).days
            except (OSError, ValueError):
                age = None
            if age is None or age >= int(self.opt("mf_archive_every_days", 7)):
                back = max(int(self.opt("mf_archive_back_days", 10)), min((age or 0) + 3, 60))
                a2 = self.H - dt.timedelta(days=back)
                got = self.step("mf", f"hourly archive {a2:%Y-%m-%dT%H}..{self.H:%Y-%m-%dT%H}",
                                lambda p: p.recent("hourly", a2, self.H))
                out.update(got)
                if got:
                    state.parent.mkdir(parents=True, exist_ok=True)
                    tmp = state.with_suffix(".part")
                    tmp.write_text(f"{self.D}\n")
                    os.replace(tmp, state)
        try:
            aggregate_hours(self.cfg, "mf", {self._hour_of(path) for path in out} - {None})
        except Exception as exc:
            log.exception("%s mf aggregation failed: %s", self.name, exc)
            self.results.append(("mf", "aggregation", "FAIL", 0, 0, 0, 0, 0))
        return out

    def _imgw_archive(self):
        """Poland: telemetry months that appeared and validated files that appeared or were replaced; the window
        files of their hours, and the monthly files of months the monthly cycle no longer does."""
        from .monthly import aggregate_month
        first = self.D.replace(day=1)
        for _ in range(int(self.opt("monthly_months", 2)) - 1):
            first = (first - dt.timedelta(days=1)).replace(day=1)

        def after(part):
            hours = {self._hour_of(path) for path in part} - {None}
            aggregate_hours(self.cfg, "imgw", hours)
            days = {dt.datetime.strptime(Path(path).stem[-8:], "%Y%m%d").date() for path in part
                    if self._hour_of(path) is None} | {h.date() for h in hours}
            for m in sorted({d.replace(day=1) for d in days if d < first}):
                aggregate_month(self.cfg, m, ("imgw",))
        self.step("imgw", "archive", lambda p: p.archive(self.now, after))

    def _dwd_catchup(self):
        """DWD: hourly `recent` (PR at sea level, and hours the live runs missed) and the official daily
        values (RR +1 day, TAM), refreshed by DWD once a day."""
        nh = self._catchup_hours()
        a, b = self.H - dt.timedelta(hours=nh - 1), self.H
        out = self.step("dwd", f"hourly recent {a:%Y-%m-%dT%H}..{b:%Y-%m-%dT%H}",
                        lambda p: p.hourly_products(a, b, "recent"))
        d0 = self.D - dt.timedelta(days=max(int(self.opt("dwd_daily_days", 10)), nh // 24 + 2))
        self.step("dwd", f"daily recent {d0}..{self.D}", lambda p: p.daily(d0, self.D, "recent"))
        touched = {self._hour_of(path) for path in out} - {None}
        try:
            aggregate_hours(self.cfg, "dwd", touched)
        except Exception as exc:
            log.exception("%s dwd aggregation failed: %s", self.name, exc)
            self.results.append(("dwd", "aggregation", "FAIL", 0, 0, 0, 0, 0))
        return out

    def run_country(self, p: str):
        """One European country: the last eu_country_hours, then the stream's own catch-up. After a gap
        (PPI maintenance, outage) both reach back to the last good run of this country + 3 h, capped at
        what the source keeps ([cycle] eu_country_max_hours_by, default eu_country_max_hours)."""
        nh = int(dict(self.opt("eu_country_hours_by", {})).get(p, self.opt("eu_country_hours", 48)))
        cap = int(dict(self.opt("eu_country_max_hours_by", {})).get(p, self.opt("eu_country_max_hours", 240)))
        state = self.cfg.folder("run") / f"eu_{p}_last_ok.txt"
        try:
            last = dt.datetime.fromisoformat(state.read_text().strip())
            gap = int((self.H - last).total_seconds() // 3600) + 3
        except (OSError, ValueError):
            gap = 0                       # first run: the normal window
        self.catchup_h = max(int(self.opt("eu_catchup_hours", 72)), min(gap, cap))
        if p != "ukmo":                   # ukmo: by observation time only the last hours; its catch-up
            nh = max(nh, min(gap, cap))   # (files by upload time) covers the gap
        if gap > 48:
            log.warning("%s: last good run %s, reading %d h back (catch-up %d h)", self.name,
                        state.read_text().strip() if state.exists() else "-", nh, self.catchup_h)
        got = {}
        if p == "mf":                     # live API (H-23..H), official daily values, hourly archive (own gap logic)
            got.update(self._mf_catchup())
        elif p in ("ea", "sepa"):         # last 72 h or more (EA live + archive) and the agency's daily totals
            got.update(self._ukrain_catchup(p))
        else:
            got.update(self._eu(nh, [p]).get(p, {}))
            if p == "imgw":               # does the saver run? then the archives
                self.step("imgw", "saver", lambda q: q.check_saver(self.now))
                self._imgw_archive()
            elif p == "knmi":             # hourly, daily and gauge files that are new or were replaced
                out = self.step("knmi", "changed files", lambda q: q.changed(self.D))
                self._aggregate("knmi", out)
                got.update(out)
            elif p == "dwd":              # hourly `recent` (PR, yesterday's hours) and official daily values
                got.update(self._dwd_catchup())
            elif p == "ukmo":             # files uploaded late, then PR and FG from the API
                got.update(self._ukmo_catchup())
        watch = {**EU_WATCH, **IT_WATCH}
        if p in watch:
            self.alerts({p: got}, watch={p: watch[p]}, state_name=f"eu_{p}_counts.json")
        if self.results and all(r[2] == "ok" for r in self.results):
            state.parent.mkdir(parents=True, exist_ok=True)
            tmp = state.with_suffix(".part")
            tmp.write_text(f"{self.H:%Y-%m-%dT%H}\n")
            os.replace(tmp, state)

    def run_it_hourly(self):
        out = self._eu(int(self.opt("it_hourly_hours", 3)), ["italiameteo"])
        self.alerts(out, watch=IT_WATCH, state_name="it_hourly_counts.json")

    def run_it_catchup(self):
        self._eu(int(self.opt("it_catchup_hours", 72)), ["italiameteo"])

    def run_hourly(self):
        out = self._hourly(int(self.opt("hourly_hours", 3)), "latest-hour")
        self.alerts(out)

    def run_catchup(self):
        # SMHI per-station latest-day (~1200 requests) once a day only; the hourly
        # runs get SMHI from station-set/all latest-hour
        smhi = "latest-day" if self.H.hour in self.opt("smhi_catchup_hours", [0]) else None
        self._hourly(int(self.opt("catchup_hours", 72)), smhi)

    def _daily(self, frost_days: tuple[int, int], fmi_days: tuple[int, int], smhi_period,
               dmi_days: tuple[int, int] | None = None, pws_days: tuple[int, int] | None = None):
        dmi_days = dmi_days or frost_days
        f0, f1 = (self.D - dt.timedelta(days=k) for k in frost_days)
        m0, m1 = (self.D - dt.timedelta(days=k) for k in fmi_days)
        self.step("fmi", f"daily {m0}..{m1}", lambda p: p.daily(m0, m1))
        if smhi_period:
            self.step("smhi", f"daily {smhi_period}", lambda p: p.daily(smhi_period))
        if "dmi" in self.cfg.providers:
            d0, d1 = (self.D - dt.timedelta(days=k) for k in dmi_days)
            self.step("dmi", f"daily {d0}..{d1}", lambda p: p.daily(d0, d1))
        if pws_days and "pws" in self.cfg.providers:
            w0, w1 = (self.D - dt.timedelta(days=k) for k in pws_days)
            self.step("pws", f"daily {w0}..{w1}", lambda p: p.daily(w0, w1))
        self.step("frost", f"daily {f0}..{f1}", lambda p: p.daily(f0, f1))      # last, see _hourly

    def run_daily(self):
        smhi = "latest-day" if self.H.hour in self.opt("smhi_daily_hours", [7, 12, 20]) else None
        pws = ((int(self.opt("pws_daily_days", 3)) - 1, 0)
               if self.H.hour in self.opt("pws_daily_hours", [7, 19]) else None)
        self._daily((int(self.opt("daily_days", 3)) - 1, 0), (int(self.opt("fmi_daily_days", 4)) - 1, 0), smhi,
                    (int(self.opt("dmi_daily_days", 3)) - 1, 0), pws)

    def run_dailylate(self):
        n = int(self.opt("late_days", 14))
        self._daily((n, 1), (n, 1), "latest-months", None, (int(self.opt("pws_late_days", 4)), 1))
        self.compare()
        self.clean_logs()

    def run_monthly(self):
        """Monthly files of the last `monthly_months` months (default 2: previous and
        current); local only, no downloads."""
        from .monthly import aggregate_month
        m = self.D.replace(day=1)
        months = []
        for _ in range(int(self.opt("monthly_months", 2))):
            months.append(m)
            m = (m - dt.timedelta(days=1)).replace(day=1)
        for m in reversed(months):
            t0 = time.monotonic()
            try:
                res = aggregate_month(self.cfg, m)
                self.results.append(("monthly", m.strftime("%Y-%m"), "ok", 0, 0,
                                     sum(1 for r in res if r.stations), sum(r.stations for r in res),
                                     round(time.monotonic() - t0)))
            except Exception as exc:
                log.exception("monthly %s failed: %s", m.strftime("%Y-%m"), exc)
                self.results.append(("monthly", m.strftime("%Y-%m"), "FAIL", 0, 0, 0, 0,
                                     round(time.monotonic() - t0)))

    def compare(self):
        """CASE v2 / CASE v3 comparison of the days in [compare] days_back."""
        from .compare import compare_day
        for k in self.opt("days_back_compare", None) or self.cfg.get("compare", "days_back", [1, 7]):
            day = self.D - dt.timedelta(days=int(k))
            t0 = time.monotonic()
            try:
                compare_day(self.cfg, day)
                self.results.append(("compare", str(day), "ok", 0, 0, 0, 0, round(time.monotonic() - t0)))
            except Exception as exc:
                log.exception("compare %s failed: %s", day, exc)
                self.results.append(("compare", str(day), "FAIL", 0, 0, 0, 0, round(time.monotonic() - t0)))

    # ------------------------------------------------------------- housekeeping
    def alerts(self, out: dict, watch: dict | None = None, state_name: str = "hourly_counts.json"):
        """0 stations for a watched provider/element in `alert_runs` hourly runs in a row
        -> one line in log/ALERT_%Y%m%d.txt."""
        state_file = self.cfg.folder("run") / state_name
        try:
            state = json.loads(state_file.read_text())
        except (OSError, ValueError):
            state = {}
        runs = int(self.opt("alert_runs", 3))
        lines = []
        for prov, codes in (watch or WATCH).items():
            if prov not in self.cfg.providers or (watch is not None and prov not in out):
                continue                       # (European streams: not part of this run)
            summary = out.get(prov, {})
            for code in codes:
                n = sum(v[0] for k, v in summary.items()
                        if Path(k).name.startswith(f"{self.cfg.prefix(prov)}_{code}_20"))
                hist = (state.get(f"{prov}:{code}", []) + [n])[-runs:]
                state[f"{prov}:{code}"] = hist
                if len(hist) == runs and not any(hist):
                    lines.append(f"{self.now:%Y-%m-%dT%H:%M} {prov} {code}: 0 stations in the last {runs} hourly runs\n")
        state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_file.with_suffix(".part")
        tmp.write_text(json.dumps(state))
        os.replace(tmp, state_file)
        if lines:
            alert = Path(self.cfg.paths["root"]) / "log" / f"ALERT_{self.now:%Y%m%d}.txt"
            alert.parent.mkdir(parents=True, exist_ok=True)
            with open(alert, "a") as f:
                f.writelines(lines)
            for l in lines:
                log.error("ALERT %s", l.strip())

    def clean_logs(self):
        keep = float(self.opt("log_keep_days", 90))
        root = Path(self.cfg.paths["root"]) / "log"
        limit = time.time() - keep * 86400
        n = 0
        for p in root.rglob("*"):
            if p.is_file() and p.stat().st_mtime < limit:
                p.unlink()
                n += 1
        for p in sorted((q for q in root.rglob("*") if q.is_dir()), reverse=True):
            try:
                p.rmdir()
            except OSError:
                pass
        log.info("logs older than %.0f days removed: %d files", keep, n)

    def summary_line(self, start: dt.datetime, end: dt.datetime, rc: int) -> str:
        parts = [f"{start:%Y-%m-%dT%H:%M:%S}", f"{end:%Y-%m-%dT%H:%M:%S}", self.name, f"rc={rc}"]
        for prov, label, status, req, ret, nf, ns, sec in self.results:
            parts.append(f"{prov}[{label}]={status}/req{req}/retry{ret}/files{nf}/lines{ns}/{sec}s")
        return " ".join(parts) + "\n"


def run_cycle(cfg: Config, name: str, now: dt.datetime | None = None, factories=None) -> int:
    """Lock, log file, the cycle, summary line. Returns the exit code."""
    start = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    cyc = Cycle(cfg, name, now, factories)          # an unknown name fails here, before any file is written
    logdir = cfg.folder("log", start)
    logdir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(logdir / f"{start:%Y%m%dT%H%M%S}_{name}.log")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s",
                                           "%Y-%m-%dT%H:%M:%S"))
    root = logging.getLogger()
    root.addHandler(handler)
    if root.level > logging.INFO or root.level == logging.NOTSET:
        root.setLevel(logging.INFO)
    try:
        try:
            wait = float((cfg.get("cycle", "lock_wait_minutes", {}) or {}).get(name, 0))
            with Lock(cfg, LOCK_GROUP.get(name, name), float(cfg.get("cycle", "lock_stale_minutes", 75)), wait):
                log.info("cycle %s start (H=%s, job %s on %s)", name, cyc.H.strftime("%Y-%m-%dT%H"),
                         os.environ.get("JOB_ID", "-"), socket.gethostname())
                rc = cyc.run()
        except Busy as exc:
            log.warning("cycle %s skipped: %s", name, exc)
            rc = 0
            cyc.results.append(("-", "lock", "skipped", 0, 0, 0, 0, 0))
        end = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
        summary = Path(cfg.paths["root"]) / "log" / f"summary_{start:%Y%m}.txt"
        with open(summary, "a") as f:
            f.write(cyc.summary_line(start, end, rc))
        log.info("cycle %s end, rc=%d (%.0f s)", name, rc, (end - start).total_seconds())
        return rc
    finally:
        root.removeHandler(handler)
        handler.close()
