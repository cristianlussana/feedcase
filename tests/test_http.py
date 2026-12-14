import pytest
import requests

from feedcase.http import Http, HttpError
from tests.fakes import FakeResponse


class Session:
    def __init__(self, seq):
        self.seq = list(seq)
        self.headers = {}
        self.calls = 0

    def get(self, url, params=None, timeout=None, auth=None):
        self.calls += 1
        x = self.seq.pop(0)
        if isinstance(x, Exception):
            raise x
        return x


def make(seq, retries=4):
    waits = []
    h = Http(retries=retries, backoff=[1, 2, 3], sleep=waits.append, session=Session(seq))
    return h, waits


def test_retry_then_ok():
    h, waits = make([requests.Timeout("slow"), FakeResponse(503, "busy", {"Retry-After": "7"}),
                     FakeResponse(200, "ok")])
    r = h.get("https://x")
    assert r.status_code == 200 and waits == [1, 7] and h.retried == 2 and h.requests == 3


def test_404_is_returned_other_4xx_raise():
    h, _ = make([FakeResponse(404, "none")])
    assert h.get("https://x").status_code == 404
    h, waits = make([FakeResponse(400, "bad request")])
    with pytest.raises(HttpError, match="400"):
        h.get("https://x")
    assert waits == []


def test_give_up():
    h, waits = make([FakeResponse(429, "")] * 4)
    with pytest.raises(HttpError, match="giving up after 4"):
        h.get("https://x")
    assert waits == [1, 2, 3]


def test_401_retried_once():
    h, waits = make([FakeResponse(401, "Unauthorized"), FakeResponse(200, "ok")])
    assert h.get("https://x").status_code == 200 and waits == [1] and h.retried == 1
    h, waits = make([FakeResponse(401, "Unauthorized"), FakeResponse(401, "Unauthorized")])
    with pytest.raises(HttpError, match="401"):
        h.get("https://x")
    assert waits == [1]


def test_dropped_reply_is_retried():
    import requests
    h, waits = make([requests.exceptions.ChunkedEncodingError("Response ended prematurely"),
                     FakeResponse(200, "ok")])
    assert h.get("https://x").status_code == 200 and waits == [1] and h.retried == 1
