"""Hypercorn must serve when started off the main thread (app.py start_flask).

start_flask runs in the NunbaGUI thread. Without a shutdown_trigger,
hypercorn calls loop.add_signal_handler, which on macOS/Linux raises
RuntimeError (set_wakeup_fd only works in main thread). app.py caught that
and fell back to Waitress, which cannot carry websockets, so
ws://<desktop>/peer_link answered 401 and phones never linked.

_hc_runner passes app._hypercorn_serve_kwargs() to hypercorn's serve; these
tests run that helper from the main thread and from a worker thread, and
serve with what it returns.  Every server started here is stopped at the
end of its test through an event the test sets (as HARTOS
tests/unit/test_serve_stack.py does), so none keeps a port for the rest of
the run.
"""
import asyncio
import os
import socket
import sys
import threading
import time
import urllib.request

import pytest

hypercorn_asyncio = pytest.importorskip("hypercorn.asyncio")
from hypercorn.config import Config  # noqa: E402

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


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


def _get(port, deadline=5.0):
    end = time.time() + deadline
    while time.time() < end:
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1).read()
        except OSError:
            time.sleep(0.1)
    return None


class _WorkerServer:
    """Serve _hello from a worker thread, as start_flask does in NunbaGUI.

    ``kwargs_for(stop)`` runs IN the worker thread, inside its loop, the way
    _hc_runner calls _hypercorn_serve_kwargs(); ``stop`` is the event
    ``close()`` sets to end the server.
    """

    def __init__(self, kwargs_for):
        self.port = _free_port()
        self.errors = []
        self.kwargs = None
        self._loop = asyncio.new_event_loop()
        self._stop = asyncio.Event()
        cfg = Config()
        cfg.bind = [f"127.0.0.1:{self.port}"]

        async def _runner():
            self.kwargs = kwargs_for(self._stop)
            await hypercorn_asyncio.serve(_hello, cfg, **self.kwargs)

        def _run():
            asyncio.set_event_loop(self._loop)
            try:
                self._loop.run_until_complete(_runner())
            except BaseException as exc:  # noqa: BLE001 - recorded for the test
                self.errors.append(exc)

        self._thread = threading.Thread(target=_run, daemon=True)
        self._thread.start()

    def close(self):
        if self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout=10)
        assert not self._thread.is_alive(), "hypercorn did not stop"
        self._loop.close()


@pytest.fixture
def worker_server():
    servers = []

    def start(kwargs_for):
        srv = _WorkerServer(kwargs_for)
        servers.append(srv)
        return srv

    yield start
    for srv in servers:
        srv.close()


def test_on_the_main_thread_hypercorn_keeps_its_signal_handling():
    from app import _hypercorn_serve_kwargs
    assert threading.current_thread() is threading.main_thread()
    assert _hypercorn_serve_kwargs() == {}


def test_off_the_main_thread_app_hands_hypercorn_a_trigger_and_it_serves(worker_server):
    from app import _hypercorn_serve_kwargs
    srv = worker_server(lambda stop: _hypercorn_serve_kwargs(stop_event=stop))
    assert _get(srv.port) == b"ok"
    assert srv.errors == []
    assert set(srv.kwargs) == {"shutdown_trigger"}


def test_the_trigger_app_hands_hypercorn_stops_it(worker_server):
    from app import _hypercorn_serve_kwargs
    srv = worker_server(lambda stop: _hypercorn_serve_kwargs(stop_event=stop))
    assert _get(srv.port) == b"ok"
    srv.close()
    assert srv.errors == []
    assert _get(srv.port, deadline=0.5) is None


def test_the_default_trigger_never_fires_on_its_own(worker_server):
    # In the app no stop_event is passed: the server must keep serving.
    from app import _hypercorn_serve_kwargs

    def kwargs_for(stop):
        kw = _hypercorn_serve_kwargs()
        # Stop it at teardown: wait on both the app's trigger and ours.
        async def either():
            done, pending = await asyncio.wait(
                [asyncio.ensure_future(kw["shutdown_trigger"]()),
                 asyncio.ensure_future(stop.wait())],
                return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
        return {"shutdown_trigger": either}

    srv = worker_server(kwargs_for)
    assert _get(srv.port) == b"ok"
    time.sleep(0.5)
    assert _get(srv.port) == b"ok"
    assert srv.errors == []


@pytest.mark.skipif(sys.platform == "win32", reason="Windows takes the NotImplementedError path")
def test_without_a_trigger_hypercorn_dies_off_the_main_thread(worker_server):
    # Why the helper exists: hypercorn's own behaviour off the main thread.
    srv = worker_server(lambda stop: {})
    srv._thread.join(timeout=5)
    assert srv.errors and isinstance(srv.errors[0], RuntimeError)
    assert _get(srv.port, deadline=0.5) is None
