"""HTTP GET with retries (timeouts, 429, 5xx), waiting Retry-After or a backoff.

404 is returned to the caller (it means "no data" for FMI/SMHI/Frost); 401 is retried
`auth_retries` times (default 1: Frost v1 answered one 401 in the middle of a run on
14 Dec 2026, credentials fine); other 4xx raise at once. Credentials, if any, are passed as `auth` (header), never in URLs
or logs.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Callable

import requests

log = logging.getLogger("feedcase.http")

RETRY_STATUS = (429, 500, 502, 503, 504)


class HttpError(RuntimeError):
    pass


class DeadlineError(HttpError):
    """The time allowed for all requests of this client is used up (`set_deadline`)."""


class Http:
    def __init__(self, timeout_connect: float = 20, timeout_read: float = 600,
                 retries: int = 5, backoff: list[float] | tuple[float, ...] = (30, 60, 120),
                 user_agent: str = "feedcase", auth=None,
                 sleep: Callable[[float], None] = time.sleep,
                 session: requests.Session | None = None, auth_retries: int = 1):
        self.timeout = (timeout_connect, timeout_read)
        self.retries = max(1, int(retries))
        self.backoff = list(backoff) or [30]
        self.sleep = sleep
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = user_agent
        self.auth = auth
        self.auth_retries = max(0, int(auth_retries))
        self.requests = 0
        self.retried = 0
        self.deadline: float | None = None        # time.monotonic() after which nothing is asked any more

    def set_deadline(self, seconds: float) -> None:
        """No request, retry or wait goes on for longer than `seconds` from now (DeadlineError)."""
        self.deadline = time.monotonic() + seconds

    def _left(self) -> float:
        return float("inf") if self.deadline is None else self.deadline - time.monotonic()

    @classmethod
    def from_config(cls, cfg, auth=None) -> "Http":
        return cls(timeout_connect=cfg.get("http", "timeout_connect", 20),
                   timeout_read=cfg.get("http", "timeout_read", 600),
                   retries=cfg.get("http", "retries", 5),
                   backoff=cfg.get("http", "backoff", [30, 60, 120]),
                   user_agent=cfg.get("http", "user_agent", "feedcase"), auth=auth,
                   auth_retries=cfg.get("http", "auth_retries", 1))

    def _wait(self, attempt: int, resp: requests.Response | None) -> float:
        if resp is not None:
            ra = resp.headers.get("Retry-After")
            if ra and ra.strip().isdigit():
                return float(ra)
        return float(self.backoff[min(attempt, len(self.backoff) - 1)])

    def get(self, url: str, params: dict | None = None, headers: dict | None = None) -> requests.Response:
        """GET with retries. Returns the response for 200 and 404; raises HttpError otherwise."""
        last = ""
        n401 = 0
        for attempt in range(self.retries):
            resp = None
            left = self._left()
            if left <= 1:
                raise DeadlineError(f"{url}: no time left for this client ({last or 'not asked'})")
            try:
                self.requests += 1
                timeout = self.timeout if left > max(self.timeout) else tuple(min(t, left) for t in self.timeout)
                resp = self.session.get(url, params=params, timeout=timeout, auth=self.auth,
                                        **({"headers": headers} if headers else {}))
                if resp.status_code in (200, 404):
                    return resp
                last = f"HTTP {resp.status_code}: {resp.text[:300]!r}"
                if resp.status_code == 401 and n401 < self.auth_retries:
                    n401 += 1
                elif resp.status_code not in RETRY_STATUS:
                    raise HttpError(f"{url}: {last}")
            except (requests.ConnectionError, requests.Timeout,
                    requests.exceptions.ChunkedEncodingError,
                    requests.exceptions.ContentDecodingError) as exc:
                # ChunkedEncodingError = "Response ended prematurely": the server dropped the
                # connection while sending the reply (Frost v1, 14 Dec 2026)
                # without the parameters of the address: they can hold a signature (KNMI downloads)
                last = re.sub(r"\?[^\s'\")]*", "?...", f"{type(exc).__name__}: {exc}")
            if attempt + 1 < self.retries:
                wait = self._wait(attempt, resp)
                if wait >= self._left():
                    raise DeadlineError(f"{url}: no time left for another try ({last})")
                self.retried += 1
                log.warning("GET %s failed (%s), retry %d/%d in %.0f s",
                            url, last, attempt + 1, self.retries - 1, wait)
                self.sleep(wait)
        raise HttpError(f"{url}: giving up after {self.retries} tries ({last})")
