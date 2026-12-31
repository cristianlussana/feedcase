"""Small fakes for HTTP responses (no network in tests)."""

import json


class FakeResponse:
    def __init__(self, status=200, content=b"", headers=None):
        self.status_code = status
        self.content = content if isinstance(content, bytes) else content.encode()
        self.headers = headers or {}

    @property
    def text(self):
        return self.content.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content)


class FakeHttp:
    """Maps URL (+ sorted params) to responses; records calls."""

    def __init__(self, routes):
        self.routes = routes          # callable(url, params) -> FakeResponse
        self.calls = []
        self.requests = 0
        self.retried = 0
        self.headers = None           # of the last request

    def get(self, url, params=None, headers=None):
        self.calls.append((url, dict(params or {})))
        self.headers = headers
        self.requests += 1
        return self.routes(url, params or {})
