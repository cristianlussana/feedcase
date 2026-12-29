"""CASE file names (as in CASE v2) and their folders."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from .config import Config


def hourly_name(prefix: str, code: str, when: dt.datetime) -> str:
    """e.g. frost_Norway_TA_2026120112.txt (hour of the observation, UTC)."""
    return f"{prefix}_{code}_{when:%Y%m%d%H}.txt"


def daily_name(prefix: str, code: str, day: dt.date, window: str | None = None) -> str:
    """e.g. frost_Norway_RR_20261201.txt (official daily value) or
    frost_Norway_RR_06to06_20261201.txt (computed by CASE over a window)."""
    w = f"_{window}" if window else ""
    return f"{prefix}_{code}{w}_{day:%Y%m%d}.txt"


def monthly_name(prefix: str, code: str, month: dt.date, window: str | None = None) -> str:
    """e.g. frost_Norway_RR_202612.txt or frost_Norway_RR_06to06_202612.txt."""
    w = f"_{window}" if window else ""
    return f"{prefix}_{code}{w}_{month:%Y%m}.txt"


def window_label(end_hour: int) -> str:
    """'06to06', '18to18', '00to00' for a 24-hour window ending at end_hour."""
    if not 0 <= end_hour <= 23:
        raise ValueError(f"end_hour must be 0..23, got {end_hour}")
    return f"{end_hour:02d}to{end_hour:02d}"


def hourly_path(cfg: Config, provider: str, code: str, when: dt.datetime) -> Path:
    return cfg.folder("hour01", when, provider) / hourly_name(cfg.prefix(provider), code, when)


def daily_path(cfg: Config, provider: str, code: str, day: dt.date,
               window: str | None = None) -> Path:
    return cfg.folder("day", day, provider) / daily_name(cfg.prefix(provider), code, day, window)


def monthly_path(cfg: Config, provider: str, code: str, month: dt.date,
                 window: str | None = None) -> Path:
    return cfg.folder("month", month, provider) / monthly_name(cfg.prefix(provider), code, month, window)
