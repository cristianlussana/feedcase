"""Configuration (TOML) and the folders feedcase writes to.

Rule: nothing is ever written to /tmp. Every configured path is checked, and the
temporary folder of Python (and of the libraries it calls) is set to the `tmp`
path of the configuration.
"""

from __future__ import annotations

import datetime as dt
import os
import tempfile
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PATH_KEYS = ("root", "hour01", "day", "month", "meta", "run", "tmp", "log")
FORBIDDEN_ROOTS = ("/tmp", "/var/tmp", "/dev/shm")


class ConfigError(ValueError):
    """Raised for a missing or invalid configuration entry."""


def _is_forbidden(path: str) -> bool:
    p = os.path.normpath(path)
    return any(p == r or p.startswith(r + "/") for r in FORBIDDEN_ROOTS)


DAILY_FUNCTIONS = ("mean", "max", "min", "sum")


@dataclass(frozen=True)
class DailyProduct:
    """A daily value computed by CASE from 24 hourly files (CASE v2 postprocess).

    provider: frost/fmi/smhi; input: hourly element (e.g. TA); fun: mean/max/min/sum;
    end_hour: last hour of the window (6 -> 06to06, 18 -> 18to18, 0 -> 00to00);
    out: output element (e.g. TAMRR); frac: minimum fraction of valid hours.
    """

    provider: str
    input: str
    fun: str
    end_hour: int
    out: str
    frac: float = 0.9


@dataclass
class Config:
    """Paths (strftime patterns, UTC), provider prefixes and daily products."""

    paths: dict[str, str]
    providers: dict[str, str] = field(default_factory=dict)
    daily: list[DailyProduct] = field(default_factory=list)
    frac_rule: str = "per_station"
    source: str = ""
    sections: dict = field(default_factory=dict)

    def get(self, section: str, key: str, default=None):
        """A value from another section ([http], [fmi], [smhi], [dem]); in strings
        `{root}` is replaced by the root path."""
        value = self.sections.get(section, {}).get(key, default)
        if isinstance(value, str):
            value = value.replace("{root}", self.paths["root"])
        return value

    def daily_products(self, provider: str | None = None,
                       end_hour: int | None = None) -> list[DailyProduct]:
        """Daily products, optionally only for one provider and/or window."""
        return [d for d in self.daily
                if (provider is None or d.provider == provider)
                and (end_hour is None or d.end_hour == end_hour)]

    def nation(self, provider: str | None) -> str | None:
        """Nation folder of a European stream ([eu] table), else None."""
        if not provider:
            return None
        return (self.sections.get("eu") or {}).get(provider)

    def folder(self, key: str, when: dt.datetime | dt.date | None = None,
               provider: str | None = None) -> Path:
        """Folder for `key`; strftime patterns are filled in with `when` (UTC). For a
        European stream ([eu] table) the data folders (hour01, day, month) are under
        {root}/eu/<nation>/ instead of {root}/."""
        if key not in self.paths:
            raise ConfigError(f"unknown path key {key!r}")
        pattern = self.paths[key]
        nation = self.nation(provider) if key in ("hour01", "day", "month") else None
        if nation:
            root = self.paths["root"].rstrip("/")
            if pattern.startswith(root + "/"):
                pattern = f"{root}/eu/{nation}" + pattern[len(root):]
        if "%" in pattern:
            if when is None:
                raise ConfigError(f"path {key!r} needs a date: {pattern}")
            pattern = when.strftime(pattern)
        return Path(pattern)

    def prefix(self, provider: str) -> str:
        """File name prefix of a provider, e.g. 'frost_Norway'."""
        try:
            return self.providers[provider]
        except KeyError as exc:
            raise ConfigError(f"unknown provider {provider!r}") from exc

    def override_paths(self, items: list[str]) -> None:
        """Replace paths from KEY=PATTERN strings (e.g. for tests or backfills)."""
        for item in items:
            key, sep, value = item.partition("=")
            if not sep or key not in self.paths:
                raise ConfigError(f"bad path override {item!r} (use KEY=PATTERN, KEY in "
                                  f"{', '.join(self.paths)})")
            value = value.replace("{root}", self.paths["root"])
            if not os.path.isabs(value):
                raise ConfigError(f"path {key!r} must be absolute: {value}")
            if _is_forbidden(value):
                raise ConfigError(f"path {key!r} is under a temporary system folder "
                                  f"(never write to /tmp): {value}")
            if key == "root":
                # paths derived from the old root move with it
                old = self.paths["root"].rstrip("/")
                for k, v in self.paths.items():
                    if k != "root" and (v == old or v.startswith(old + "/")):
                        self.paths[k] = value.rstrip("/") + v[len(old):]
            self.paths[key] = value

    def setup_tmp(self) -> Path:
        """Create the temporary folder and make Python and child processes use it."""
        tmp = self.folder("tmp")
        tmp.mkdir(parents=True, exist_ok=True)
        os.environ["TMPDIR"] = str(tmp)
        tempfile.tempdir = str(tmp)
        return tmp


def load_config(path: str | os.PathLike) -> Config:
    """Read a TOML configuration and check it."""
    path = Path(path)
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except FileNotFoundError as exc:
        raise ConfigError(f"configuration not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc

    paths_raw = raw.get("paths", {})
    missing = [k for k in PATH_KEYS if k not in paths_raw]
    if missing:
        raise ConfigError(f"{path}: [paths] lacks {', '.join(missing)}")
    root = str(paths_raw["root"])
    paths = {k: str(v).replace("{root}", root) for k, v in paths_raw.items()}
    for key, value in paths.items():
        if not os.path.isabs(value):
            raise ConfigError(f"{path}: path {key!r} must be absolute: {value}")
        if _is_forbidden(value):
            raise ConfigError(f"{path}: path {key!r} is under a temporary system folder "
                              f"(never write to /tmp): {value}")
    providers = {k: str(v) for k, v in raw.get("providers", {}).items()}
    daily = []
    for n, d in enumerate(raw.get("aggregate", {}).get("daily", []), start=1):
        try:
            prod = DailyProduct(provider=str(d["provider"]), input=str(d["input"]),
                                fun=str(d["fun"]), end_hour=int(d["end_hour"]),
                                out=str(d["out"]), frac=float(d.get("frac", 0.9)))
        except KeyError as exc:
            raise ConfigError(f"{path}: [aggregate] daily entry {n} lacks {exc}") from exc
        if prod.provider not in providers:
            raise ConfigError(f"{path}: [aggregate] daily entry {n}: unknown provider {prod.provider!r}")
        if prod.fun not in DAILY_FUNCTIONS:
            raise ConfigError(f"{path}: [aggregate] daily entry {n}: fun must be one of {DAILY_FUNCTIONS}")
        if not 0 <= prod.end_hour <= 23:
            raise ConfigError(f"{path}: [aggregate] daily entry {n}: end_hour must be 0..23")
        if not 0 < prod.frac <= 1:
            raise ConfigError(f"{path}: [aggregate] daily entry {n}: frac must be in (0, 1]")
        daily.append(prod)
    keys = [(d.provider, d.out, d.end_hour) for d in daily]
    if len(keys) != len(set(keys)):
        raise ConfigError(f"{path}: two [aggregate] daily entries write the same file")
    frac_rule = str(raw.get("aggregate", {}).get("frac_rule", "per_station"))
    if frac_rule not in ("casev2", "per_station"):
        raise ConfigError(f"{path}: [aggregate] frac_rule must be 'casev2' or 'per_station'")
    sections = {k: v for k, v in raw.items()
                if k not in ("paths", "providers", "aggregate") and isinstance(v, dict)}
    for sec in sections.values():
        for key, value in sec.items():
            if isinstance(value, str) and value.startswith(("/", "{root}")):
                full = value.replace("{root}", root)
                if _is_forbidden(full):
                    raise ConfigError(f"{path}: {key!r} is under a temporary system folder "
                                      f"(never write to /tmp): {full}")
    return Config(paths=paths, providers=providers, daily=daily, frac_rule=frac_rule,
                  source=str(path), sections=sections)
