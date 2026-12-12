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


@dataclass
class Config:
    """Paths (strftime patterns, UTC) and provider prefixes."""

    paths: dict[str, str]
    providers: dict[str, str] = field(default_factory=dict)
    source: str = ""

    def folder(self, key: str, when: dt.datetime | dt.date | None = None) -> Path:
        """Folder for `key`; strftime patterns are filled in with `when` (UTC)."""
        if key not in self.paths:
            raise ConfigError(f"unknown path key {key!r}")
        pattern = self.paths[key]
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
    return Config(paths=paths, providers=providers, source=str(path))
