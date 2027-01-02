"""Monitor data: station counts per file (CASE v3 and CASE v2), job steps from the
summary lines, the nightly comparison numbers and the newest file per element.

Everything is kept in monthly CSV files in the monitor cache folder
(``[monitor] cache_dir``) and updated incrementally: a file is counted again only
while it is younger than ``recount_hours`` (files may still change) or when it was
never counted. A missing file is an empty cell (not 0, not -1); an empty file
(0 bytes) has 0 stations.
"""

from __future__ import annotations

import datetime as dt
import io
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from .. import storage
from ..config import Config

HOURLY_ELEMENTS = ["TA", "TA_010", "UU", "PR", "FF", "DD", "FG", "RR_1", "RR_010",
                   "TAX_1", "TAN_1"]
DAILY_ELEMENTS = ["RR", "TAM", "TAMRR", "TAN", "TAX"]
DAILY_WINDOWS = ["", "06to06", "18to18", "00to00"]

SUMMARY_RE = re.compile(r"^(?P<start>\S+)\s+(?P<end>\S+)\s+(?P<cycle>\S+)\s+rc=(?P<rc>\d+)\s*(?P<rest>.*)$")
STEP_RE = re.compile(r"(?P<prov>[a-z]+)\[(?P<what>[^\]]*)\]=(?P<status>ok|FAIL)/req(?P<req>\d+)"
                     r"/retry(?P<retry>\d+)/files(?P<files>\d+)/lines(?P<lines>\d+)/(?P<secs>[\d.]+)s")
COMPARE_RE = re.compile(r"^(?P<prov>[a-z]+)\s+(?P<kind>hour01|day)\s+(?P<el>\S+)\s+(?P<files>\d+)\s+"
                        r"(?P<both>\d+)\s+(?P<only_v2>\d+)\s+(?P<only_v3>\d+)\s+(?P<val_diff>\d+)\s+"
                        r"(?P<max>[\d.]+|inf)\s+(?P<meta>\d+)\s+(?P<sefi>\d+)/(?P<known>\d+)/"
                        r"(?P<nofile>\d+)/(?P<unknown>\d+)")


@dataclass
class MonitorSettings:
    out_dir: Path
    staging_dir: Path
    cache_dir: Path
    v2_raw: Path | None
    providers: dict[str, str]            # short name -> file prefix
    hourly_elements: list[str] = field(default_factory=lambda: list(HOURLY_ELEMENTS))
    daily_elements: list[str] = field(default_factory=lambda: list(DAILY_ELEMENTS))
    daily_windows: list[str] = field(default_factory=lambda: list(DAILY_WINDOWS))
    hourly_window_days: int = 7
    daily_window_days: int = 60
    baseline_days: int = 30
    recount_hours: int = 72
    jobs_days: int = 14
    compare_days: int = 60
    expected_jobs: int = 112
    stem: str = ""                       # table name prefix ("" main, "eu_" Europe section)

    @classmethod
    def from_config(cls, cfg: Config) -> "MonitorSettings":
        g = lambda k, d=None: cfg.get("monitor", k, d)  # noqa: E731
        wanted = g("providers")
        providers = {p: pre for p, pre in cfg.providers.items()
                     if (wanted is None or pre in wanted or p in wanted) and not cfg.nation(p)
                     and p != "pws"}
        v2 = None
        if g("compare_v2", True):
            root = cfg.get("compare", "v2_root")
            if root and Path(root, "raw").is_dir():
                v2 = Path(root, "raw")
        return cls(out_dir=Path(g("out_dir")), staging_dir=Path(g("staging_dir")),
                   cache_dir=Path(g("cache_dir", "{root}/monitor")),
                   v2_raw=v2, providers=providers,
                   hourly_elements=list(g("hourly_elements", HOURLY_ELEMENTS)),
                   daily_elements=list(g("daily_elements", DAILY_ELEMENTS)),
                   daily_windows=list(g("daily_windows", DAILY_WINDOWS)),
                   hourly_window_days=int(g("hourly_window_days", 7)),
                   daily_window_days=int(g("daily_window_days", 60)),
                   baseline_days=int(g("baseline_days", 30)),
                   recount_hours=int(g("recount_hours", 72)),
                   jobs_days=int(g("jobs_days", 14)),
                   compare_days=int(g("compare_days", 60)),
                   expected_jobs=int(g("expected_jobs", 112)))


# ------------------------------------------------------------------ helpers
def count_stations(path: Path) -> int | None:
    """Station lines of a file (lines minus header); None if the file does not exist."""
    try:
        n = sum(1 for line in storage.read_bytes(path).splitlines() if line.strip())
    except FileNotFoundError:
        return None
    return max(0, n - 1)


def _atomic_csv(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    df.to_csv(tmp, sep=";", index=False)
    os.replace(tmp, path)


def _months(start: dt.datetime, end: dt.datetime) -> list[str]:
    out, m = [], dt.date(start.year, start.month, 1)
    while m <= end.date():
        out.append(f"{m:%Y%m}")
        m = dt.date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    return out


def _read_months(cache: Path, stem: str, months: list[str], parse: list[str]) -> pd.DataFrame:
    parts = []
    for m in months:
        p = cache / f"{stem}_{m}.csv"
        if p.is_file():
            parts.append(pd.read_csv(p, sep=";", parse_dates=parse,
                                     dtype={"window": str}, keep_default_na=True))
    if not parts:
        return pd.DataFrame()
    df = pd.concat(parts, ignore_index=True)
    if "window" in df:
        df["window"] = df["window"].fillna("")
    return df


def _write_months(cache: Path, stem: str, df: pd.DataFrame, tcol: str) -> None:
    for m, part in df.groupby(df[tcol].dt.strftime("%Y%m")):
        _atomic_csv(part.sort_values(list(part.columns[:4])), cache / f"{stem}_{m}.csv")


# ------------------------------------------------------------------ counts
def update_hourly_counts(cfg: Config, s: MonitorSettings, now: dt.datetime) -> pd.DataFrame:
    """Hourly station counts for the last baseline+window days; returns that table."""
    end = now.replace(minute=0, second=0, microsecond=0)
    start = end - dt.timedelta(days=max(s.baseline_days, s.hourly_window_days))
    months = _months(start, end)
    old = _read_months(s.cache_dir, s.stem + "hour01", months, ["time"])
    done = set()
    if not old.empty:
        keep = old[old["time"] < end - dt.timedelta(hours=s.recount_hours)]
        done = set(zip(keep["time"], keep["provider"], keep["element"]))
    else:
        keep = old
    rows, t = [], start
    while t <= end:
        d2 = s.v2_raw / "hour01" / f"{t:%Y/%m/%d}" if s.v2_raw else None
        for prov, pre in s.providers.items():
            d3 = cfg.folder("hour01", t, prov)
            for el in s.hourly_elements:
                if (pd.Timestamp(t), prov, el) in done:
                    continue
                name = f"{pre}_{el}_{t:%Y%m%d%H}.txt"
                rows.append((t, prov, el, count_stations(d3 / name),
                             count_stations(d2 / name) if d2 else None))
        t += dt.timedelta(hours=1)
    new = pd.DataFrame(rows, columns=["time", "provider", "element", "n_v3", "n_v2"])
    new["time"] = pd.to_datetime(new["time"])
    df = pd.concat([x for x in (keep, new) if not x.empty], ignore_index=True)
    # keep whole months already stored outside the window
    allold = _read_months(s.cache_dir, s.stem + "hour01", months, ["time"])
    if not allold.empty:
        df = pd.concat([allold[allold["time"] < start], df], ignore_index=True)
    df = df.drop_duplicates(["time", "provider", "element"], keep="last")
    for c in ("n_v3", "n_v2"):
        df[c] = pd.to_numeric(df[c]).astype("Int64")
    _write_months(s.cache_dir, s.stem + "hour01", df, "time")
    return df[df["time"] >= start].reset_index(drop=True)


def update_daily_counts(cfg: Config, s: MonitorSettings, now: dt.datetime) -> pd.DataFrame:
    today = now.date()
    start = today - dt.timedelta(days=max(s.baseline_days, s.daily_window_days))
    months = _months(dt.datetime.combine(start, dt.time()), now)
    allold = _read_months(s.cache_dir, s.stem + "day", months, ["date"])
    limit = pd.Timestamp(today - dt.timedelta(days=max(1, s.recount_hours // 24 + 14)))
    done = set()
    keep = allold
    if not allold.empty:
        keep = allold[allold["date"] < limit]
        done = set(zip(keep["date"], keep["provider"], keep["element"], keep["window"]))
    rows, d = [], start
    while d <= today:
        d2 = s.v2_raw / "day" / f"{d:%Y/%m/%d}" if s.v2_raw else None
        for prov, pre in s.providers.items():
            d3 = cfg.folder("day", d, prov)
            for el in s.daily_elements:
                for w in s.daily_windows:
                    if (pd.Timestamp(d), prov, el, w) in done:
                        continue
                    name = f"{pre}_{el}{'_' + w if w else ''}_{d:%Y%m%d}.txt"
                    rows.append((d, prov, el, w, count_stations(d3 / name),
                                 count_stations(d2 / name) if d2 else None))
        d += dt.timedelta(days=1)
    new = pd.DataFrame(rows, columns=["date", "provider", "element", "window", "n_v3", "n_v2"])
    new["date"] = pd.to_datetime(new["date"])
    df = pd.concat([x for x in (keep, new) if not x.empty], ignore_index=True)
    df = df.drop_duplicates(["date", "provider", "element", "window"], keep="last")
    for c in ("n_v3", "n_v2"):
        df[c] = pd.to_numeric(df[c]).astype("Int64")
    _write_months(s.cache_dir, s.stem + "day", df, "date")
    return df[df["date"] >= pd.Timestamp(start)].reset_index(drop=True)


def add_ratio(df: pd.DataFrame, keys: list[str], hour_of_day: bool) -> pd.DataFrame:
    """ratio = n_v3 / median of n_v3 over the table (per keys and, for hourly data,
    per hour of day). Missing files give NaN; median 0 gives NaN."""
    df = df.copy()
    g = keys + (["hod"] if hour_of_day else [])
    if hour_of_day:
        df["hod"] = df["time"].dt.hour
    n = df["n_v3"].astype("float")
    med = n.groupby([df[k] for k in g]).transform("median")
    df["baseline"] = med
    df["ratio"] = (n / med.where(med > 0)).astype("float")
    return df


# ------------------------------------------------------------------ jobs
def parse_summary_line(line: str) -> list[dict]:
    m = SUMMARY_RE.match(line.strip())
    if not m:
        return []
    start = pd.Timestamp(m["start"])
    end = pd.Timestamp(m["end"])
    base = dict(start=start, end=end, cycle=m["cycle"], rc=int(m["rc"]),
                secs=(end - start).total_seconds())
    steps = [dict(base, provider=s["prov"], what=s["what"].split()[0] if s["what"] else "",
                  ok=s["status"] == "ok", req=int(s["req"]), retry=int(s["retry"]),
                  files=int(s["files"]), lines=int(s["lines"]), step_secs=float(s["secs"]))
             for s in STEP_RE.finditer(m["rest"])]
    return steps or [dict(base, provider="", what="", ok=True, req=0, retry=0, files=0,
                          lines=0, step_secs=0.0)]


def read_jobs(cfg: Config, s: MonitorSettings, now: dt.datetime) -> pd.DataFrame:
    """Job steps of the last jobs_days days from log/summary_%Y%m.txt."""
    start = now - dt.timedelta(days=s.jobs_days)
    logdir = Path(cfg.paths["root"]) / "log"
    rows = []
    for m in _months(start, now):
        p = logdir / f"summary_{m}.txt"
        if p.is_file():
            for line in p.read_text(errors="replace").splitlines():
                rows.extend(parse_summary_line(line))
    cols = ["start", "end", "cycle", "rc", "secs", "provider", "what", "ok", "req", "retry",
            "files", "lines", "step_secs"]
    df = pd.DataFrame(rows, columns=cols)
    if df.empty:
        return df
    df = df.drop_duplicates()
    return df[df["start"] >= pd.Timestamp(start)].reset_index(drop=True)


def alert_time(line: str) -> dt.datetime | None:
    """Time of an ALERT line as read_alerts gives it ("ALERT_20270101.txt: 2027-01-01T18:04 frost PR: ...")."""
    try:
        return dt.datetime.strptime(line.split(": ", 1)[1].split()[0], "%Y-%m-%dT%H:%M")
    except (IndexError, ValueError):
        return None


def read_alerts(cfg: Config, now: dt.datetime, hours: float = 24) -> list[str]:
    """ALERT lines of the last `hours` (a line without a readable time is kept)."""
    logdir = Path(cfg.paths["root"]) / "log"
    out, first = [], now - dt.timedelta(hours=hours)
    d = now.date()
    while d >= first.date():
        p = logdir / f"ALERT_{d:%Y%m%d}.txt"
        if p.is_file():
            lines = [f"{p.name}: {l}" for l in p.read_text(errors="replace").splitlines() if l.strip()]
            out += [l for l in lines if (alert_time(l) or now) >= first]
        d -= dt.timedelta(days=1)
    return out


def unfinished_jobs(cfg: Config, now: dt.datetime, cycles, hours: float = 24, running_minutes: float = 65) -> list[tuple]:
    """(start, cycle) of the cycle jobs of the last `hours` that have a job log but no summary line: killed
    (SGE stops a cycle job after 1 h). Jobs started in the last `running_minutes` may still run: left out."""
    log_ = Path(cfg.paths["root"]) / "log"
    first, last = now - dt.timedelta(hours=hours), now - dt.timedelta(minutes=running_minutes)
    ended = set()
    for m in _months(first, now):
        p = log_ / f"summary_{m}.txt"
        if p.is_file():
            for line in p.read_text(errors="replace").splitlines():
                w = line.split(None, 3)
                if len(w) >= 3:
                    ended.add((w[0], w[2]))
    out = []
    for m in _months(first, now):
        for p in (log_ / m[:4] / m[4:]).glob("*T*_*.log"):
            stamp, _, cycle = p.stem.partition("_")
            if cycle not in cycles:
                continue
            try:
                start = dt.datetime.strptime(stamp, "%Y%m%dT%H%M%S")
            except ValueError:
                continue
            if first <= start <= last and (f"{start:%Y-%m-%dT%H:%M:%S}", cycle) not in ended:
                out.append((start, cycle))
    return sorted(out)


# ------------------------------------------------------------------ comparison
def parse_compare_text(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        m = COMPARE_RE.match(line)
        if m:
            r = {k: m[k] for k in ("prov", "kind", "el")}
            for k in ("files", "both", "only_v2", "only_v3", "val_diff", "meta", "sefi",
                      "known", "nofile", "unknown"):
                r[k] = int(m[k])
            r["max"] = float(m["max"])
            rows.append(r)
    return rows


def read_compare(cfg: Config, s: MonitorSettings, now: dt.datetime) -> pd.DataFrame:
    out = cfg.get("compare", "out")
    rows = []
    for k in range(1, s.compare_days + 1):
        d = (now - dt.timedelta(days=k)).date()
        if not out:
            break
        p = Path(d.strftime(out)) / f"compare_{d:%Y%m%d}.txt"
        if p.is_file():
            rows += [dict(r, date=pd.Timestamp(d)) for r in parse_compare_text(p.read_text())]
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ freshness
def update_freshness(cfg: Config, s: MonitorSettings, hourly: pd.DataFrame,
                     now: dt.datetime) -> pd.DataFrame:
    """One row per monitor run, provider and element: newest hour with a file, and the
    lag in hours. Kept in fresh_%Y%m.csv; returns the last jobs_days days."""
    have = hourly[hourly["n_v3"].notna() & (hourly["n_v3"] > 0)]
    newest = have.groupby(["provider", "element"])["time"].max().reset_index()
    stamp = pd.Timestamp(now.replace(second=0, microsecond=0))
    newest["run"] = stamp
    newest["lag_h"] = (stamp - newest["time"]).dt.total_seconds() / 3600.0
    newest = newest.rename(columns={"time": "newest"})[["run", "provider", "element", "newest", "lag_h"]]
    months = _months(now - dt.timedelta(days=s.jobs_days), now)
    old = _read_months(s.cache_dir, s.stem + "fresh", months, ["run", "newest"])
    parts = [x for x in (old, newest) if not x.empty]
    if not parts:
        return pd.DataFrame(columns=["run", "provider", "element", "newest", "lag_h"])
    df = pd.concat(parts, ignore_index=True)
    df = df.drop_duplicates(["run", "provider", "element"], keep="last")
    _write_months(s.cache_dir, s.stem + "fresh", df, "run")
    return df[df["run"] >= stamp - pd.Timedelta(days=s.jobs_days)].reset_index(drop=True)


# ------------------------------------------------------------------ stations (maps)
def read_stations(path: Path) -> pd.DataFrame | None:
    """sourceId, lon, lat, value (float, NaN for NA) of one station file; None if missing."""
    try:
        data = storage.read_bytes(path)
    except FileNotFoundError:
        return None
    if not data:
        return pd.DataFrame(columns=["sourceId", "lon", "lat", "z", "value"])
    df = pd.read_csv(io.BytesIO(data), sep=";", dtype={"sourceId": str}, na_values=["NA"])
    return df[["sourceId", "lon", "lat", "z", "value"]]


def availability(cfg: Config, s: MonitorSettings, element: str, end: dt.datetime,
                 hours: int) -> pd.DataFrame:
    """Per station: fraction of the `hours` hourly files up to `end` (CASE v3) with a value."""
    seen: dict[tuple, list] = {}
    for k in range(hours):
        t = end - dt.timedelta(hours=k)
        for prov, pre in s.providers.items():
            df = read_stations(cfg.folder("hour01", t, prov) / f"{pre}_{element}_{t:%Y%m%d%H}.txt")
            if df is None:
                continue
            for sid, lon, lat in df.loc[df["value"].notna(), ["sourceId", "lon", "lat"]].itertuples(index=False):
                e = seen.setdefault((prov, sid), [lon, lat, 0])
                e[2] += 1
    return pd.DataFrame([(p, sid, lon, lat, n / hours) for (p, sid), (lon, lat, n) in seen.items()],
                        columns=["provider", "sourceId", "lon", "lat", "frac"])
