"""Command line: ``uv run feedcase <command> ...``."""

from __future__ import annotations

import argparse
import sys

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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="feedcase", description=__doc__)
    p.add_argument("--version", action="version", version=f"feedcase {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check-config", help="read and check a configuration file")
    c.add_argument("--config", required=True, help="TOML configuration file")
    c.add_argument("--create-tmp", action="store_true",
                   help="also create the temporary folder of the configuration")
    c.set_defaults(func=cmd_check_config)
    args = p.parse_args(argv)
    try:
        return args.func(args)
    except ConfigError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
