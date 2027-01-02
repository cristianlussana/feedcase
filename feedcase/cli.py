"""Command line: ``uv run feedcase <command> ...``."""

from __future__ import annotations

import argparse
import sys

import datetime as dt

from . import __version__
from .config import ConfigError, load_config


def cmd_check_config(args: argparse.Namespace) -> int:
    """Read the configuration, print the folders, create the temporary folder."""
    cfg = load_config(args.config)
    print(f"configuration: {cfg.source}")
    for key, value in cfg.paths.items():
        print(f"  {key:7s} {value}")
    for key, value in cfg.providers.items():
        print(f"  provider {key}: {value}")
    if args.create_tmp:
        print(f"temporary folder ready: {cfg.setup_tmp()}")
    return 0


def _date(text: str) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a date (YYYY-MM-DD): {text}") from exc


def cmd_aggregate(args: argparse.Namespace) -> int:
    """Daily values from hourly files (CASE v2 postprocess06/18/00)."""
    from .aggregate import aggregate_day

    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    products = [p for p in cfg.daily
                if (not args.provider or p.provider in args.provider)
                and (args.window is None or p.end_hour in args.window)]
    if not products:
        print("no daily products selected")
        return 1
    day = args.date_from
    while day <= args.date_to:
        for p in products:
            res = aggregate_day(cfg, p, day)
            what = f"{p.provider} {p.input}->{p.out} {p.fun} {p.end_hour:02d}to{p.end_hour:02d} {day}"
            if res.stats is None:
                print(f"{what}: no station with enough data, no file")
            else:
                print(f"{what}: {res.stations} stations -> {res.path} ({res.stats})")
        day += dt.timedelta(days=1)
    return 0


def cmd_monthly(args: argparse.Namespace) -> int:
    """Monthly files from the daily files."""
    from .monthly import aggregate_month
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    unknown = [p for p in args.provider or () if p not in cfg.providers]
    if unknown:
        raise ConfigError(f"unknown provider: {', '.join(unknown)}")
    m, last = _month(args.month_from), _month(args.month_to or args.month_from)
    while m <= last:
        for r in aggregate_month(cfg, m, args.provider):
            w = f"_{r.window}" if r.window else ""
            print(f"{m:%Y-%m} {r.provider:5} {r.element}{w}: {r.stations} stations"
                  f"{' (written)' if r.written else ''}")
        m = (m + dt.timedelta(days=32)).replace(day=1)
    return 0


def cmd_ecad(args: argparse.Namespace) -> int:
    """ECA&D day files: build into staging, compare, install (by hand)."""
    import json
    from . import ecad
    from .cycle import Busy, Lock
    need = {"build": ("date_from", "date_to"), "compare": ("release", "ref", "date_from", "date_to"),
            "install": ("release",)}[args.action]
    missing = [n for n in need if not getattr(args, n)]
    if missing:
        raise ConfigError(f"ecad {args.action}: give " + ", ".join("--" + n.replace("date_", "") for n in missing))
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    if args.action == "compare":
        rep = ecad.compare(cfg, args.release, args.ref, _date(args.date_from), _date(args.date_to))
        print(json.dumps(rep["counts"], indent=1))
        for k, v in rep["examples"].items():
            print(f"{k} (first {min(len(v), 10)} of the listed):")
            for x in v[:10]:
                print("  " + x)
        return 0 if not (rep["counts"].get("different") or rep["counts"].get("only_ref")
                         or rep["counts"].get("only_staging")) else 2
    stale = float(cfg.get("ecad", "lock_stale_hours", 24)) * 60
    try:
        with Lock(cfg, "ecad", stale):
            if args.action == "build":
                summary = ecad.build(cfg, _date(args.date_from), _date(args.date_to), args.elements,
                                     args.source, args.accept_new)
                print(json.dumps(summary, indent=1))
            else:
                print(json.dumps(ecad.install(cfg, args.release, args.dry_run), indent=1))
    except Busy as exc:
        print(f"another ECA&D run is going on: {exc}")
        return 1
    except ecad.EcadError as exc:
        print(f"ECA&D: {exc}")
        return 1
    return 0


def cmd_copyv2(args: argparse.Namespace) -> int:
    """Copy CASE v2 files into CASE v3 where CASE v3 has none (history)."""
    import json
    from .copyv2 import copy_v2
    from .cycle import Busy, Lock
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    try:
        with Lock(cfg, "copyv2", 72 * 60):
            s = copy_v2(cfg, _date(args.date_from), _date(args.date_to), args.providers,
                        tuple(args.kinds), args.dry_run)
    except Busy as exc:
        print(f"another copyv2 run is going on: {exc}")
        return 1
    print(json.dumps({"total": s["total"], "seconds": s["seconds"]}, indent=1))
    if s["total"].get("failed"):
        print(f"{s['total']['failed']} files could not be copied: see case_real_v3/copyv2/<run>/failed.txt")
    years = sorted({k.split()[0] for k in s["per_year"]})
    for y in years:
        line = ", ".join(f"{k.split(' ', 1)[1]}: {v.get('copied', 0)}/{v.get('in CASE v3 already', 0)}"
                         for k, v in s["per_year"].items() if k.startswith(y) and not k.endswith("other"))
        print(f"{y} (copied/already) {line}")
    return 0


def _month(text: str) -> dt.date:
    try:
        return dt.datetime.strptime(text, "%Y-%m").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"month must be YYYY-MM, got {text!r}") from exc


def _hour(text: str) -> dt.datetime:
    for fmt in ("%Y-%m-%dT%H", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            t = dt.datetime.strptime(text.rstrip("Z"), fmt)
            return t.replace(minute=0, second=0)
        except ValueError:
            pass
    raise argparse.ArgumentTypeError(f"not an hour (YYYY-MM-DDTHH): {text}")


def _print_summary(summary: dict) -> None:
    for path, (n, stats) in summary.items():
        print(f"{path}: {n} stations ({stats})")
    print(f"files: {len(summary)}")


def cmd_download(args: argparse.Namespace) -> int:
    """Download FMI or SMHI data (as CASE v2) and merge them into the CASE v3 files."""
    from .http import Http

    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    auth = None
    if args.provider == "frost":
        from .providers.frost import FrostError, read_credentials
        cred = cfg.get("frost", "credentials")
        try:
            auth = read_credentials(cred)
        except (OSError, FrostError) as exc:
            raise ConfigError(f"Frost v1 credentials ({cred}): {exc}") from exc
    http = Http.from_config(cfg, auth=auth)
    if args.provider == "frost":
        from .providers.frost import Frost
        frost = Frost(cfg, http)
        if args.what == "hourly":
            summary = frost.hourly(_hour(args.date_from), _hour(args.date_to or args.date_from))
        else:
            summary = frost.daily(_date(args.date_from), _date(args.date_to or args.date_from))
        if frost.missing_location:
            print(f"Frost v1 stations without a location (not written): {sorted(frost.missing_location)}")
    elif args.provider in ("ea", "sepa"):
        # UK rain gauges; EA: --ea-source archive (default here: quality flags, whole history), live or both
        from .cycle import make_dem
        from .providers.ukrain import make_ukrain
        p = make_ukrain(args.provider, cfg, http, make_dem(cfg))
        if args.what == "hourly":
            a, b = _hour(args.date_from), _hour(args.date_to or args.date_from)
            summary = p.hourly(a, b, args.ea_source) if args.provider == "ea" else p.hourly(a, b)
        else:
            summary = p.daily(_date(args.date_from), _date(args.date_to or args.date_from))
    elif args.provider == "mf":
        # France: --mf-source archive (default; whole history, every period downloaded once, split into
        # {root}/run/mf_cache: remove that folder when the back-fill is done) or live (last 23 h)
        from .cycle import make_dem
        from .providers.meteofrance import DAILY_CODES, HOURLY_CODES, make_meteofrance
        p = make_meteofrance(cfg, http, make_dem(cfg))
        table = HOURLY_CODES if args.what == "hourly" else DAILY_CODES
        codes = tuple(args.elements or table)
        bad = [c for c in codes if c not in table]
        if bad or (args.mf_source == "live" and args.what != "hourly"):
            raise ConfigError(f"mf {args.what} elements: {', '.join(table)}; live: --what hourly only")
        read = _hour if args.what == "hourly" else _date
        a, b = read(args.date_from), read(args.date_to or args.date_from)
        summary = (p.hourly(a, b, codes) if args.mf_source == "live"
                   else p.history(args.what, a, b, cfg.folder("run") / "mf_cache", codes))
    elif args.provider == "dwd":
        # DWD: --dwd-period now (10-min, today), recent (hourly/daily, ~550 days), historical
        # (one pass per year; zips kept in {root}/run/dwd_cache so each is downloaded once)
        from .providers.dwd import DAILY_CODES, HOURLY_CODES, Dwd, historical_overlaps
        p = Dwd(cfg, http)
        table = HOURLY_CODES if args.what == "hourly" else DAILY_CODES
        codes = tuple(args.elements or table)
        bad = [c for c in codes if c not in table]
        if bad:
            raise ConfigError(f"dwd {args.what} elements: {', '.join(table)}")
        per = args.dwd_period
        if per == "historical":
            p.cache = cfg.folder("run") / "dwd_cache"
        summary = {}
        if args.what == "hourly":
            a, b = _hour(args.date_from), _hour(args.date_to or args.date_from)
            if per == "now":
                summary = p.hourly(a, b, codes)
            else:
                y = a.year
                while y <= b.year:
                    ya, yb = max(a, dt.datetime(y, 1, 1)), min(b, dt.datetime(y, 12, 31, 23))
                    part = p.hourly_products(ya, yb, per, codes,
                                             only=(lambda n, y=y: historical_overlaps(n, y, y)))
                    print(f"{y}: {len(part)} files, {sum(n for n, _ in part.values())} station lines", flush=True)
                    summary.update(part)
                    y += 1
        else:
            d0, d1 = _date(args.date_from), _date(args.date_to or args.date_from)
            y = d0.year
            while y <= d1.year:
                ya, yb = max(d0, dt.date(y, 1, 1)), min(d1, dt.date(y, 12, 31))
                part = p.daily(ya, yb, "recent" if per == "now" else per, codes,
                               only=(lambda n, y=y: historical_overlaps(n, y - 1, y)))
                print(f"{y}: {len(part)} files, {sum(n for n, _ in part.values())} station lines", flush=True)
                summary.update(part)
                y += 1
    elif args.provider == "imgw":
        # history from the archives (the live service holds only the newest values); IMGW days --from .. --to
        from .cycle import make_dem
        from .providers.imgw import DAILY_CODES, HOURLY_CODES, make_imgw
        table = HOURLY_CODES if args.what == "hourly" else DAILY_CODES
        bad = [c for c in args.elements or () if c not in table]
        if bad:
            raise ConfigError(f"imgw {args.what} elements: {', '.join(table)} (not {', '.join(bad)})")
        p = make_imgw(cfg, http, make_dem(cfg))
        summary = p.history(args.what, _date(args.date_from), _date(args.date_to or args.date_from),
                            tuple(args.elements or table), say=lambda t: print(t, flush=True))
        if not summary:
            print("ERROR imgw: nothing written", file=sys.stderr)
            return 1
    elif args.provider == "knmi":
        # Netherlands: every file of the period, one day at a time; waits when the quota (1000 requests/h) is used up
        from .cycle import make_dem
        from .providers.knmi import make_knmi
        if args.elements:
            raise ConfigError("knmi: a file holds all elements, --elements is not possible")
        read = _hour if args.what == "hourly" else _date
        summary = make_knmi(cfg, http, make_dem(cfg)).history(
            args.what, read(args.date_from), read(args.date_to or args.date_from), args.knmi_source,
            say=lambda t: print(t, flush=True))
        if not summary:
            print("ERROR knmi: nothing written", file=sys.stderr)
            return 1
    elif args.provider == "italiameteo":
        # archive back-fill: one day at a time (one request per network), polite pause
        from .cycle import make_dem
        from .providers.italiameteo import ELEMENTS, ItaliaMeteo
        codes = tuple(args.elements or ELEMENTS)
        bad = [c for c in codes if c not in ELEMENTS]
        if bad or args.what != "hourly":
            raise ConfigError(f"italiameteo: --what hourly, elements {', '.join(ELEMENTS)}")
        p = ItaliaMeteo(cfg, http, make_dem(cfg))
        p.pause = max(p.pause, float(args.pause))
        a, b = _hour(args.date_from), _hour(args.date_to or args.date_from)
        summary = {}
        while a <= b:
            e = min(b, a.replace(hour=23))
            day = p.hourly(a, e, codes)
            summary.update(day)
            print(f"{a:%Y-%m-%d}: {len(day)} files, {sum(n for n, _ in day.values())} station lines", flush=True)
            a = e + dt.timedelta(hours=1)
    elif args.provider in ("lt", "lv", "ee"):
        from .cycle import make_dem
        from .providers.baltic import EE_FIELDS, LT_FIELDS, LV_FIELDS, make_baltic
        table = {"lt": LT_FIELDS, "lv": LV_FIELDS, "ee": EE_FIELDS}[args.provider]
        codes = tuple(args.elements or table)
        bad = [c for c in codes if c not in table]
        if bad or args.what != "hourly":
            raise ConfigError(f"{args.provider}: --what hourly, elements {', '.join(table)}")
        p = make_baltic(args.provider, cfg, http, make_dem(cfg))
        a, b = _hour(args.date_from), _hour(args.date_to or args.date_from)
        summary = {}
        if args.provider == "lt":          # one day at a time (52 requests per day)
            while a <= b:
                e = min(b, a.replace(hour=23))
                summary.update(p.hourly(a, e, codes))
                a = e + dt.timedelta(hours=1)
        else:                              # Latvia/Estonia read whole files: one pass
            summary = p.hourly(a, b, codes)
    elif args.provider == "dmi":
        from .providers.dmi import DAILY as DMI_DAILY, HOURLY as DMI_HOURLY, Dmi
        dmi = Dmi(cfg, http)
        table = DMI_HOURLY if args.what == "hourly" else DMI_DAILY
        codes = tuple(args.elements or table)
        bad = [c for c in codes if c not in table]
        if bad:
            raise ConfigError(f"DMI {args.what} elements: {', '.join(table)} (not {', '.join(bad)})")
        if args.what == "hourly":
            summary = dmi.hourly(_hour(args.date_from), _hour(args.date_to or args.date_from), codes)
        else:
            summary = dmi.daily(_date(args.date_from), _date(args.date_to or args.date_from), codes)
        if dmi.no_height:
            print(f"DMI stations without a height in the station list: {' '.join(sorted(dmi.no_height))}")
    elif args.provider == "fmi":
        from .providers.fmi import Fmi
        dem = None
        demfile = cfg.get("dem", "file")
        if demfile:
            from pathlib import Path
            if Path(demfile).exists():
                from .dem import Dem
                dem = Dem(demfile, float(cfg.get("dem", "max_km", 2.0)))
        fmi = Fmi(cfg, http, dem)
        if args.what == "hourly":
            summary = fmi.hourly(_hour(args.date_from), _hour(args.date_to or args.date_from))
        else:
            summary = fmi.daily(_date(args.date_from), _date(args.date_to or args.date_from))
        if fmi.no_elev:
            print(f"FMI stations not in the station list ({len(fmi.no_elev)}; z from the DEM): "
                  + " ".join(sorted(fmi.no_elev)))
    else:
        from .providers.smhi import Smhi
        from .providers.smhi import DAILY, HOURLY
        smhi = Smhi(cfg, http)
        if args.stations:
            smhi.only = {s.strip() for s in args.stations.split(",") if s.strip()}
        table = HOURLY if args.what == "hourly" else DAILY
        codes = tuple(args.elements or table)
        bad = [c for c in codes if c not in table]
        if bad:
            raise ConfigError(f"SMHI {args.what} elements: {', '.join(table)} (not {', '.join(bad)})")
        first = _hour(args.date_from) if args.date_from and args.what == "hourly" else None
        last = _hour(args.date_to) if args.date_to and args.what == "hourly" else None
        if args.period == "corrected-archive":
            if not args.date_from:
                raise ConfigError("SMHI corrected-archive: give --from (and --to; default: now)")
            now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, minute=0, second=0, microsecond=0)
            last = last or now
            if args.what == "daily" and not args.date_to:
                args.date_to = now.date().isoformat()
        if args.what == "hourly" and args.period == "latest-hour":
            summary = smhi.latest_hour(codes)
        elif args.what == "hourly":
            summary = smhi.hourly_period(args.period, codes, start=first, end=last)
        else:
            if args.period == "latest-hour":
                raise ConfigError("SMHI daily values: use --period latest-day, latest-months or corrected-archive")
            summary = smhi.daily(args.period, codes,
                                 first=_date(args.date_from) if args.date_from else None,
                                 last=_date(args.date_to) if args.date_to else None)
        if smhi.failed:
            print(f"SMHI requests that failed ({len(smhi.failed)}; parameter, station): {smhi.failed[:30]}")
    _print_summary(summary)
    print(f"requests: {http.requests}, retries: {http.retried}")
    return 0


def cmd_cycle(args: argparse.Namespace) -> int:
    """One operational cycle (cron -> SGE -> here)."""
    from .cycle import run_cycle
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    now = _hour(args.now) if args.now else None
    return run_cycle(cfg, args.name, now)


def cmd_compare(args: argparse.Namespace) -> int:
    """Compare CASE v2 and CASE v3 files, day by day."""
    from .compare import compare_day
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    if args.v2_root:
        cfg.sections.setdefault("compare", {})["v2_root"] = args.v2_root
    http = None
    if args.explain:
        from .cycle import make_http
        from .explain import explain_day
        http = make_http(cfg, "frost")
    d, last = _date(args.date_from), _date(args.date_to or args.date_from)
    while d <= last:
        compare_day(cfg, d)
        tag = d.strftime("%Y%m%d")
        out = __import__("pathlib").Path(d.strftime(cfg.get("compare", "out")))
        print((out / f"compare_{tag}.txt").read_text())
        if http is not None:
            explain_day(cfg, d, http, out)
            print((out / f"explain_{tag}.txt").read_text())
        d += dt.timedelta(days=1)
    return 0


def cmd_pws(args: argparse.Namespace) -> int:
    """PWS daily window files from the MET Nordic hourly station files (local, no downloads)."""
    from .cycle import make_pws
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    p = make_pws(cfg)
    day = args.date_from
    while day <= args.date_to:
        res = p.daily(day, day)
        n = sum(v[0] for v in res.values())
        print(f"pws {day}: {len(res)} files, {n} station lines")
        day += dt.timedelta(days=1)
    return 0


def cmd_eu_move(args: argparse.Namespace) -> int:
    """Move the European streams' files from raw/ to eu/<nation>/raw/ (one-off)."""
    from .eumove import eu_move
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    stats = eu_move(cfg, args.from_year, args.dry_run)
    for k, v in sorted(stats.items()):
        print(f"{k}: {v}")
    return 0


def cmd_eu_pack(args: argparse.Namespace) -> int:
    """European streams: closed months (hourly) and years (daily) into zip files; the loose files stay."""
    from . import eupack
    from .cycle import Busy, Lock
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    today = args.today or dt.datetime.now(dt.timezone.utc).date()
    if args.remove_loose and cfg.get("eu_pack", "allow_remove", False) is not True:
        raise ConfigError("--remove-loose is switched off ([eu_pack] allow_remove = false)")
    todo = eupack.periods(cfg, args.nation, args.kind, args.year_from or 0, args.year_to or 9999)
    count, failed = {}, 0

    def run():
        nonlocal failed
        for p in todo:
            try:
                if args.check:
                    r = eupack.check(p)
                elif args.unpack:
                    r = eupack.unpack(p)
                elif args.remove_loose:
                    r = eupack.remove_loose(cfg, p, today)
                else:
                    r = eupack.pack(cfg, p, today, args.dry_run, args.force)
            except Busy as exc:
                r = eupack.Result(p, "skipped", note=f"a cycle is running: {exc}")
            except Exception as exc:              # one period must not stop the others
                r = eupack.Result(p, "FAIL", note=f"{type(exc).__name__}: {exc}")
            failed += r.status == "FAIL" or bool(r.problems)
            c = count.setdefault(r.status, [0, 0, 0, 0])
            for k, v in enumerate((1, r.files, r.loose_bytes, r.zip_bytes)):
                c[k] += v
            if r.status not in ("not closed", "no zip"):
                print(r.line(), flush=True)
            for x in r.problems[:10]:
                print("  " + x, flush=True)

    try:
        if args.dry_run or args.check:
            run()
        else:
            with Lock(cfg, "eu_pack", 72 * 60):
                run()
    except Busy as exc:
        print(f"another eu-pack run is going on: {exc}")
        return 1
    for k, (n, f, a, b) in sorted(count.items()):
        print(f"{k}: {n} periods, {f} files, {a / 1e9:.2f} GB loose, {b / 1e9:.2f} GB zip")
    return 1 if failed else 0


def cmd_ukmo(args: argparse.Namespace) -> int:
    """Met Office live stream: hourly (bucket), late (files uploaded lately) or api (PR, FG)."""
    from .cycle import make_dem
    from .http import Http
    from .providers.ukmo import make_ukmo
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    http = Http.from_config(cfg)
    p = make_ukmo(cfg, http, make_dem(cfg))
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    if args.mode == "hourly":
        if not args.date_from:
            raise ConfigError("ukmo hourly: give --from (and --to)")
        summary = p.hourly(_hour(args.date_from), _hour(args.date_to or args.date_from))
    elif args.mode == "late":
        summary = p.late(now - dt.timedelta(hours=args.hours))
    else:
        summary = p.api(now)
    _print_summary(summary)
    api = p.api_http.requests if p.api_http is not None else 0
    print(f"requests: {http.requests} (bucket), {api} (API); stations not in the table: {' '.join(sorted(p.unknown)) or 'none'}; "
          f"API stations without a certain time offset: {' '.join(p.no_offset) or 'none'}")
    return 0


def cmd_imgw_save(args: argparse.Namespace) -> int:
    """Poland: save the newest values of the live services for a while (sge/imgw_save.sh, every hour)."""
    from .http import Http
    from .providers.imgw import make_imgw
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    http = Http(timeout_connect=20, timeout_read=60, retries=1, user_agent=cfg.get("http", "user_agent", "feedcase"))
    good = make_imgw(cfg, http).save(args.minutes, args.every)
    print(f"imgw-save: {good} good replies, {http.requests} requests")
    return 0 if good else 1


def cmd_monitor(args: argparse.Namespace) -> int:
    """Monitor tables, figures and index.html (see feedcase/monitor)."""
    from .monitor.run import run_monitor
    cfg = load_config(args.config)
    cfg.override_paths(args.path or [])
    cfg.setup_tmp()
    now = _hour(args.now) if args.now else None
    for p in run_monitor(cfg, now):
        print(f"wrote {p}")
    return 0


def _setup_logging() -> None:
    import logging
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        datefmt="%Y-%m-%dT%H:%M:%S")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="feedcase", description=__doc__)
    p.add_argument("--version", action="version", version=f"feedcase {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check-config", help="read and check a configuration file")
    c.add_argument("--config", required=True, help="TOML configuration file")
    c.add_argument("--create-tmp", action="store_true",
                   help="also create the temporary folder of the configuration")
    c.set_defaults(func=cmd_check_config)

    a = sub.add_parser("aggregate", help="daily values from hourly files (06to06, 18to18, 00to00)")
    a.add_argument("--config", required=True, help="TOML configuration file")
    a.add_argument("--from", dest="date_from", type=_date, required=True, help="first day D")
    a.add_argument("--to", dest="date_to", type=_date, help="last day D (default: --from)")
    a.add_argument("--provider", nargs="+", help="frost, fmi, smhi, dmi (default: all)")
    a.add_argument("--window", nargs="+", type=int, help="end hours, e.g. 6 18 0 (default: all)")
    a.add_argument("--path", action="append", metavar="KEY=PATTERN",
                   help="override a configured path, e.g. hour01=/x/%%Y/%%m/%%d (repeatable)")
    a.set_defaults(func=cmd_aggregate)

    cv = sub.add_parser("copyv2", help="copy CASE v2 frost/fmi/smhi files into CASE v3 where CASE v3 has none")
    cv.add_argument("--config", required=True, help="TOML configuration file")
    cv.add_argument("--from", dest="date_from", required=True, help="first day YYYY-MM-DD")
    cv.add_argument("--to", dest="date_to", required=True, help="last day YYYY-MM-DD")
    cv.add_argument("--providers", nargs="+", choices=("frost", "fmi", "smhi"), help="default: all three")
    cv.add_argument("--kinds", nargs="+", choices=("hour01", "day"), default=["hour01", "day"])
    cv.add_argument("--dry-run", action="store_true", help="only count")
    cv.add_argument("--path", action="append", metavar="KEY=PATTERN",
                    help="override a configured path (repeatable)")
    cv.set_defaults(func=cmd_copyv2)

    ec = sub.add_parser("ecad", help="ECA&D day files: build (staging), compare, install")
    ec.add_argument("action", choices=("build", "compare", "install"))
    ec.add_argument("--config", required=True, help="TOML configuration file")
    ec.add_argument("--from", dest="date_from", help="first day YYYY-MM-DD (build, compare)")
    ec.add_argument("--to", dest="date_to", help="last day YYYY-MM-DD (build, compare)")
    ec.add_argument("--elements", nargs="+", help="build: TG TX TN RR (default: [ecad] elements)")
    ec.add_argument("--source", help="build: ECA&D folder (default: [ecad] source)")
    ec.add_argument("--accept-new", action="store_true",
                    help="build: go on with ELEIDs not in [ecad.eleids] (warnings only)")
    ec.add_argument("--release", help="compare, install: release (YYYYMMDD, from date_timestamp.txt)")
    ec.add_argument("--ref", help="compare: day tree to compare with (read only), e.g. "
                                  "case_real_v2/raw/day/%%Y/%%m/%%d -> give .../raw/day")
    ec.add_argument("--dry-run", action="store_true", help="install: only count")
    ec.add_argument("--path", action="append", metavar="KEY=PATTERN",
                    help="override a configured path (repeatable)")
    ec.set_defaults(func=cmd_ecad)

    mo = sub.add_parser("monthly", help="monthly files from the daily files (sum/mean/max/min)")
    mo.add_argument("--config", required=True, help="TOML configuration file")
    mo.add_argument("--from", dest="month_from", required=True, help="first month YYYY-MM")
    mo.add_argument("--to", dest="month_to", help="last month YYYY-MM (default: --from)")
    mo.add_argument("--path", action="append", metavar="KEY=PATTERN",
                    help="override a configured path (repeatable)")
    mo.add_argument("--provider", nargs="+", help="only these providers (default: all)")
    mo.set_defaults(func=cmd_monthly)

    d = sub.add_parser("download", help="download Frost v1, FMI or SMHI data (CASE v2 files)")
    d.add_argument("--config", required=True, help="TOML configuration file")
    d.add_argument("--provider", required=True, choices=("frost", "fmi", "smhi", "dmi", "lt", "lv", "ee", "italiameteo", "dwd", "mf", "ea", "sepa", "imgw", "knmi"))
    d.add_argument("--ea-source", default="archive", choices=("live", "archive", "both"),
                   help="ea: archive (default; quality flags, whole history), live or both")
    d.add_argument("--mf-source", default="archive", choices=("archive", "live"),
                   help="mf: archive (default; data.gouv.fr, whole history) or live (API, last 23 h)")
    d.add_argument("--knmi-source", default="both", choices=("10min", "hourly", "both"),
                   help="knmi hourly: 10-minute files (2012-; wind, TAX_1/TAN_1), hourly files (1951-) or both (default)")
    d.add_argument("--dwd-period", default="recent", choices=("now", "recent", "historical"),
                   help="dwd: now (10-min, today), recent (~550 days) or historical (back-fill)")
    d.add_argument("--pause", default=2.5, type=float,
                   help="italiameteo: seconds between requests (default 2.5, archive back-fill)")
    d.add_argument("--what", required=True, choices=("hourly", "daily"))
    d.add_argument("--from", dest="date_from",
                   help="FMI: first hour YYYY-MM-DDTHH (hourly) or day (daily); "
                        "SMHI: optional, only write from this hour/day (corrected-archive: required)")
    d.add_argument("--to", dest="date_to", help="last hour/day (default: --from)")
    d.add_argument("--period", default="latest-hour",
                   choices=("latest-hour", "latest-day", "latest-months", "corrected-archive"),
                   help="SMHI period (corrected-archive: quality-controlled history, needs --from)")
    d.add_argument("--elements", nargs="+", help="SMHI, DMI: only these elements (e.g. TA RR_1; default: all)")
    d.add_argument("--stations", help="SMHI: only these station keys, comma-separated (checks)")
    d.add_argument("--path", action="append", metavar="KEY=PATTERN",
                   help="override a configured path (repeatable)")
    d.set_defaults(func=cmd_download)

    uk = sub.add_parser("ukmo", help="Met Office live stream: hourly, late (files uploaded lately) or api (PR, FG)")
    uk.add_argument("mode", choices=("hourly", "late", "api"))
    uk.add_argument("--config", required=True, help="TOML configuration file")
    uk.add_argument("--from", dest="date_from", help="hourly: first hour YYYY-MM-DDTHH")
    uk.add_argument("--to", dest="date_to", help="hourly: last hour (default: --from)")
    uk.add_argument("--hours", type=float, default=13, help="late: files uploaded in the last HOURS (default 13)")
    uk.add_argument("--path", action="append", metavar="KEY=PATTERN",
                    help="override a configured path (repeatable)")
    uk.set_defaults(func=cmd_ukmo)

    iw = sub.add_parser("imgw-save", help="Poland: save the live values of IMGW for an hour (sge/imgw_save.sh)")
    iw.add_argument("--config", required=True, help="TOML configuration file")
    iw.add_argument("--minutes", type=float, default=65, help="how long (default 65: runs overlap a little)")
    iw.add_argument("--every", type=float, default=300, help="seconds between two polls (default 300)")
    iw.add_argument("--path", action="append", metavar="KEY=PATTERN",
                    help="override a configured path (repeatable)")
    iw.set_defaults(func=cmd_imgw_save)

    cp = sub.add_parser("compare", help="compare CASE v2 and CASE v3 files of some days")
    cp.add_argument("--config", required=True, help="TOML configuration file")
    cp.add_argument("--from", dest="date_from", required=True, help="first day YYYY-MM-DD")
    cp.add_argument("--to", dest="date_to", help="last day (default: --from)")
    cp.add_argument("--v2-root", help="CASE v2 root (default: [compare] v2_root)")
    cp.add_argument("--explain", action="store_true",
                    help="ask Frost v1 why the 'unknown' Frost stations are missing (explain_<D>.csv/.txt)")
    cp.add_argument("--path", action="append", metavar="KEY=PATTERN",
                    help="override a configured path (repeatable)")
    cp.set_defaults(func=cmd_compare)

    from .cycle import CYCLES
    pw = sub.add_parser("pws", help="PWS daily files from the MET Nordic hourly station files ([pws])")
    pw.add_argument("--config", required=True)
    pw.add_argument("--from", dest="date_from", type=_date, required=True)
    pw.add_argument("--to", dest="date_to", type=_date, required=True)
    pw.add_argument("--path", action="append", help="KEY=PATTERN path override")
    pw.set_defaults(func=cmd_pws)
    em = sub.add_parser("eu-move", help="one-off: move European streams' files to eu/<nation>/raw")
    em.add_argument("--config", required=True)
    em.add_argument("--from-year", type=int, default=2000)
    em.add_argument("--dry-run", action="store_true")
    em.add_argument("--path", action="append", help="KEY=PATTERN path override")
    em.set_defaults(func=cmd_eu_move)
    ep = sub.add_parser("eu-pack", help="European streams: pack closed months/years into zip files (docs/archive.md)")
    ep.add_argument("--config", required=True)
    ep.add_argument("--nation", nargs="+", help="nation folders (default: all of [eu])")
    ep.add_argument("--kind", nargs="+", help="hour01, day (default: all but month)")
    ep.add_argument("--from", dest="year_from", type=int, help="first year YYYY")
    ep.add_argument("--to", dest="year_to", type=int, help="last year YYYY")
    ep.add_argument("--force", action="store_true", help="pack also a period written in the last quiet_hours")
    ep.add_argument("--today", type=_date, help="pretend today is this day (tests)")
    what = ep.add_mutually_exclusive_group()
    what.add_argument("--dry-run", action="store_true", help="only say what would be packed")
    what.add_argument("--check", action="store_true", help="compare the loose files with the zips, byte by byte")
    what.add_argument("--unpack", action="store_true", help="write missing loose files from the zips")
    what.add_argument("--remove-loose", action="store_true",
                      help="remove loose files equal to the packed ones; needs [eu_pack] allow_remove = true")
    ep.add_argument("--path", action="append", help="KEY=PATTERN path override")
    ep.set_defaults(func=cmd_eu_pack)
    mn = sub.add_parser("monitor", help="monitor figures and index.html ([monitor] in the config)")
    mn.add_argument("--config", required=True)
    mn.add_argument("--path", action="append", help="KEY=PATTERN path override")
    mn.add_argument("--now", help="UTC time YYYY-MM-DDTHH (tests, reruns)")
    mn.set_defaults(func=cmd_monitor)
    c = sub.add_parser("cycle", help="run one operational cycle (" + ", ".join(CYCLES) + ")")
    c.add_argument("name", help="one of " + ", ".join(CYCLES) + ", or eu_<stream> (one European country, "
                   "e.g. eu_dwd; streams of the [eu] table)")
    c.add_argument("--config", required=True, help="TOML configuration file")
    c.add_argument("--now", help="pretend the current time is this hour (YYYY-MM-DDTHH, UTC), for tests and repairs")
    c.add_argument("--path", action="append", metavar="KEY=PATTERN",
                   help="override a configured path (repeatable)")
    c.set_defaults(func=cmd_cycle)
    args = p.parse_args(argv)
    _setup_logging()
    if args.command == "aggregate" and args.date_to is None:
        args.date_to = args.date_from
    if args.command == "download" and args.provider in ("frost", "fmi", "dmi", "lt", "lv", "ee", "italiameteo", "dwd", "mf", "ea", "sepa", "imgw", "knmi") and not args.date_from:
        p.error(f"{args.provider} downloads need --from")
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2
    except argparse.ArgumentTypeError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
