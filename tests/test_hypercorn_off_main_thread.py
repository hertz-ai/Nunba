"""Hypercorn must serve when started off the main thread (app.py start_flask).

start_flask runs in the NunbaGUI thread. Without a shutdown_trigger,
hypercorn calls loop.add_signal_handler, which on macOS/Linux raises
RuntimeError (set_wakeup_fd only works in main thread). app.py caught that
and fell back to Waitress, which cannot carry websockets, so
ws://<desktop>/peer_link answered 401 and phones never linked.
"""
import asyncio
import pathlib
import socket
import sys
import threading
import time
import urllib.request

import pytest

hypercorn_asyncio = pytest.importorskip("hypercorn.asyncio")
from hypercorn.config import Config  # noqa: E402

APP_PY = pathlib.Path(__file__).resolve().parents[1] / "app.py"


async def _hello(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            else:
                await send({"type": "lifespan.shutdown.complete"})
                return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve_in_thread(**serve_kwargs):
    port = _free_port()
    cfg = Config()
    cfg.bind = [f"127.0.0.1:{port}"]
    errors = []

    def run():
        try:
            asyncio.run(hypercorn_asyncio.serve(_hello, cfg, **serve_kwargs))
        except BaseException as exc:  # noqa: BLE001 - recorded for the test
            errors.append(exc)

    threading.Thread(target=run, daemon=True).start()
    return port, errors


def _get(port, deadline=5.0):
    end = time.time() + deadline
    while time.time() < end:
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1).read()
        except OSError:
            time.sleep(0.1)
    return None


@pytest.mark.skipif(sys.platform == "win32", reason="Windows takes the NotImplementedError path")
def test_without_a_trigger_hypercorn_dies_off_the_main_thread():
    port, errors = _serve_in_thread()
    time.sleep(1.0)
    assert errors and isinstance(errors[0], RuntimeError)
    assert _get(port, deadline=0.5) is None


def test_with_a_trigger_hypercorn_serves_off_the_main_thread():
    port, errors = _serve_in_thread(shutdown_trigger=asyncio.Event().wait)
    assert _get(port) == b"ok"
    assert errors == []


def test_app_py_hands_hypercorn_a_trigger_off_the_main_thread():
    src = APP_PY.read_text(encoding="utf-8")
    assert "shutdown_trigger=asyncio.Event().wait" in src
