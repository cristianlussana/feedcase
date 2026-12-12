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
    a.add_argument("--provider", nargs="+", help="frost, fmi, smhi (default: all)")
    a.add_argument("--window", nargs="+", type=int, help="end hours, e.g. 6 18 0 (default: all)")
    a.add_argument("--path", action="append", metavar="KEY=PATTERN",
                   help="override a configured path, e.g. hour01=/x/%%Y/%%m/%%d (repeatable)")
    a.set_defaults(func=cmd_aggregate)
    args = p.parse_args(argv)
    if getattr(args, "date_to", "unset") is None:
        args.date_to = args.date_from
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
