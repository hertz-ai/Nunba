"""Live-HTTP client for the running Nunba desktop instance.

Journey tests under J200-series target an ALREADY-RUNNING Nunba (the
one NUNBA_LIVE_URL names, or the journey harness on :5189; never the
owner's installed app on :5000 by itself), not a freshly-imported Flask
app.  Importing main.py pulls in HARTOS + autogen + torch → many
seconds of cold start that blows past pytest's timeout.

This fixture returns a thin object that mimics the Flask
test_client API (`post(path, json=..., headers=...)` returns an
object with `status_code`, `get_json()`, `get_data(as_text=...)`)
so existing journey-style assertions work unchanged.

If the live Nunba is not reachable (CI, dev box without app
running), the fixture SKIPS the test with a clear reason.  We
never mock — we either exercise the real running instance or we
skip.
"""

from __future__ import annotations

import os
import time

import pytest
import requests

from tests.e2e.conftest import _pick_live_base_url

# Short timeouts — live tests need to run fast or bail.
DEFAULT_TIMEOUT = float(os.environ.get("NUNBA_LIVE_TIMEOUT", "8"))


class _Resp:
    """Adapter making a `requests.Response` quack like Flask's test
    response object (status_code / get_json / get_data)."""

    def __init__(self, r: requests.Response):
        self._r = r
        self.status_code = r.status_code
        self.headers = r.headers

    def get_json(self, silent: bool = False):
        try:
            return self._r.json()
        except Exception:
            if silent:
                return None
            return None

    def get_data(self, as_text: bool = False):
        if as_text:
            return self._r.text
        return self._r.content


class _LiveNunba:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self._s = requests.Session()

    def _url(self, path: str) -> str:
        if path.startswith("http"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base}{path}"

    def get(self, path: str, **kw):
        kw.setdefault("timeout", DEFAULT_TIMEOUT)
        r = self._s.get(self._url(path), **kw)
        return _Resp(r)

    def post(self, path: str, json=None, headers=None, data=None, **kw):
        kw.setdefault("timeout", DEFAULT_TIMEOUT)
        r = self._s.post(self._url(path), json=json, headers=headers, data=data, **kw)
        return _Resp(r)

    def delete(self, path: str, **kw):
        kw.setdefault("timeout", DEFAULT_TIMEOUT)
        r = self._s.delete(self._url(path), **kw)
        return _Resp(r)


@pytest.fixture
def live_nunba():
    """Return a live-HTTP client for the live Nunba the one picker names
    (tests/e2e/conftest.py _pick_live_base_url, which also checks /status):
    NUNBA_LIVE_URL, or the journey harness on :5189.  The owner's installed
    app on :5000 is driven only when NUNBA_LIVE_URL names it.

    Skips the test when no live instance is named and up.
    """
    base = _pick_live_base_url()
    if not base:
        pytest.skip("No live Nunba named and up: set NUNBA_LIVE_URL to the "
                    "instance to drive.")
    return _LiveNunba(base)


def _unique_device_id(prefix: str) -> str:
    """Return a unique device_id per test to avoid collisions with
    the running Nunba's real guest users."""
    return f"{prefix}-{int(time.time()*1000)}"
