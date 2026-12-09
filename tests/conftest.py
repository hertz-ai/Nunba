"""
conftest.py - Shared pytest fixtures for Nunba backend tests.

Provides:
- Flask test client (isolated from main.py side-effects)
- Temp directory fixtures for config files
- Mock LLM server fixture
- Auth token fixture (register + login to get JWT)
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import pytest

# Ensure project root is on sys.path so imports work
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# ---------------------------------------------------------------------------
# A test run starts no model server, leaves the installed app alone and keeps
# llama's files out of the person's home.  The whole of it is in
# tests/hermetic_run.py, the one helper every runner calls; a runner that does
# not load this file (a direct-call driver) calls install() itself.
# ---------------------------------------------------------------------------
from tests.hermetic_run import install as _make_this_run_hermetic  # noqa: E402

_make_this_run_hermetic()

# ── Layer 1: synthetic CUDA fixtures for GPU-path coverage on CPU runners ──
# Re-export synthetic_cuda / synthetic_cuda_* fixtures from conftest_cuda_mock
# so any test can request them without extra imports.
from tests.conftest_cuda_mock import (  # noqa: E402,F401  (pytest fixture re-export)
    synthetic_cuda,
    synthetic_cuda_high,
    synthetic_cuda_low,
    synthetic_cuda_mid,
    synthetic_cuda_oom,
)

# ---------------------------------------------------------------------------
# The owner's real tts_state.json is never a test's to write.
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _private_tts_state_file(tmp_path, monkeypatch):
    """Point the TTS engine's persisted-demotion file at this test's tmp dir.

    A test that makes a backend fail drives the engine's real save path.
    Without this, that save wrote ~/Documents/Nunba/data/tts_state.json
    (2026-09-27 17:42:31: seven engines demoted for 7 days on the owner's
    machine by a test run).  tests/test_tts_state_isolation.py pins it.
    """
    monkeypatch.setenv('NUNBA_TTS_STATE_PATH', str(tmp_path / 'tts_state.json'))


# ---------------------------------------------------------------------------
# main.app is used once HARTOS has finished booting it, as a person would.
# ---------------------------------------------------------------------------

#: How long one session waits for HARTOS's social tables, in all.
_HARTOS_SOCIAL_DB_WAIT_S = 180
_hartos_social_db_wait_left = _HARTOS_SOCIAL_DB_WAIT_S
_hartos_social_db_settled = False


#: _item_timeout's answer when pytest-timeout is loaded but its settings for
#: an item cannot be read: a timer may be running, of unknown length.
_UNKNOWN_TIMEOUT = object()

#: When each test's runtest protocol, and so pytest-timeout's timer, began.
_PROTOCOL_STARTED = pytest.StashKey[float]()


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    """Note when this test's timed span began.  pytest-timeout starts its
    timer in its own wrapper of this hook, before setup; tryfirst puts this
    wrapper outside it, so this time is at or before the timer's."""
    item.stash[_PROTOCOL_STARTED] = time.monotonic()
    yield


def _setup_wait_seconds(budget_left, timeout, func_only, spent=0.0):
    """How long one test's setup may still wait, out of `budget_left`.

    pytest-timeout times a test's setup with the test unless func_only, and
    timeout_method=thread ends the PROCESS when the time runs out
    (os._exit(1)).  A 180 s wait inside one test's 60 s therefore killed the
    whole session, not the test (review of f6514a7e, 2026-11-23).  A setup
    ends by its timeout less a quarter of it, up to 15 s, left to the test.
    `spent` is the time this test's timer has already run: a module fixture
    set up first in the same setup (a cold `import main`, 15.1 s measured)
    counts against it (review of 76a696a6).  No timeout (None or 0) or
    func_only: setup is not timed.  _UNKNOWN_TIMEOUT: no wait.
    """
    if timeout is _UNKNOWN_TIMEOUT:
        return 0
    if not timeout or func_only:
        return budget_left
    left_to_test = min(15.0, timeout / 4)
    return max(0, min(budget_left, timeout - left_to_test - spent))


def _item_timeout(item):
    """(timeout, func_only) that pytest-timeout applies to `item`.

    pytest-timeout not loaded: (None, False), nothing is timed.  Loaded but
    its per-item settings unreadable (its private _get_item_settings gone or
    changed): _UNKNOWN_TIMEOUT, since a marker, --timeout or PYTEST_TIMEOUT
    may set a timer this cannot see.
    """
    if not item.config.pluginmanager.hasplugin('timeout'):
        return None, False
    try:
        from pytest_timeout import _get_item_settings
        settings = _get_item_settings(item)
        return settings.timeout, settings.func_only
    except Exception:  # noqa: BLE001 - any failure: the timer is unknown
        return _UNKNOWN_TIMEOUT, False


def _hartos_social_api_ready() -> bool:
    """The social login route is on main.app AND its users table exists.

    Both, because either alone can be true early: the route is registered
    before the tables are made, and a box that ran before already has the
    tables in its data dir before the route is registered."""
    main_mod = sys.modules.get('main')
    app = getattr(main_mod, 'app', None)
    if app is None or '/api/social/auth/login' not in {
            r.rule for r in app.url_map.iter_rules()}:
        return False
    from integrations.social.models import get_engine
    from sqlalchemy import inspect
    try:
        return inspect(get_engine()).has_table('users')
    except Exception:  # noqa: BLE001 - mid-boot: not ready yet, ask again
        return False


@pytest.fixture(autouse=True)
def _hartos_social_db_ready(request):
    """Wait until the HARTOS boot that ``import main`` starts has created the
    social tables, for up to _HARTOS_SOCIAL_DB_WAIT_S in all.

    The bootstrap thread registers the social routes at steps 2-3 and creates
    their tables at step 6 (hartos_bootstrap._run_bootstrap: init_db +
    run_migrations).  A test that posted to /api/social/auth/register before
    then got a 404 (no route yet) or "sqlite3.OperationalError: no such
    table: users" (route, no table): 175 tests on macOS in #72, where the
    thread ran slower than on ubuntu and windows.  The users table exists
    only after both, so it is the condition waited on; the steps after it
    (agent engine, supervisors) are not waited for.

    Acts only once something has started that thread (a fixture imported
    main), and stops waiting for good once the tables exist, the thread ends
    (whatever it managed) or the budget is spent.  One setup waits only what
    still fits inside its own test's timeout, counted from when that test's
    timer started (_setup_wait_seconds, pytest_runtest_protocol); the next test's
    setup carries on from there.
    """
    global _hartos_social_db_wait_left, _hartos_social_db_settled
    if _hartos_social_db_settled:
        return
    boot = sys.modules.get('hartos.hartos_bootstrap')
    thread = boot.get_bootstrap_thread() if boot else None
    if thread is None:
        return
    timeout, func_only = _item_timeout(request.node)
    started = time.monotonic()
    timer_started = request.node.stash.get(_PROTOCOL_STARTED, started)
    deadline = started + _setup_wait_seconds(
        _hartos_social_db_wait_left, timeout, func_only,
        spent=started - timer_started)
    try:
        while True:
            if not thread.is_alive() or _hartos_social_api_ready():
                _hartos_social_db_settled = True
                return
            if time.monotonic() >= deadline:
                return
            time.sleep(0.5)
    finally:
        _hartos_social_db_wait_left -= time.monotonic() - started
        if _hartos_social_db_wait_left <= 0:
            _hartos_social_db_settled = True


@pytest.fixture
def windll_exists_off_windows(monkeypatch):
    """`patch('ctypes.windll.user32')` needs `ctypes.windll` to exist, and
    it only exists on Windows.  CI runs these files on ubuntu and macOS too,
    where every such patch raised AttributeError before the test body ran.
    On Windows the real one is left alone.

    One definition for every file that patches a Win32 library by that
    dotted name (it lived in tests/test_glass.py alone, and
    test_companion_ux hit the same failure): ask for it with
    ``pytestmark = pytest.mark.usefixtures('windll_exists_off_windows')``.
    """
    import ctypes
    from unittest.mock import MagicMock
    if not hasattr(ctypes, 'windll'):
        monkeypatch.setattr(ctypes, 'windll', MagicMock(), raising=False)


# ---------------------------------------------------------------------------
# The owner's real Hugging Face cache is never a test's to read or clean.
# ---------------------------------------------------------------------------

from pathlib import Path as _Path  # noqa: E402

_THE_PERSONS_HOME = _Path.home()


@pytest.fixture(autouse=True)
def _no_real_voice_venvs(monkeypatch):
    """A test's engine never looks at the machine's real voice venvs.

    A demoted voice whose install changed is import-checked in its own venv
    (TTSEngine._recheck_repaired_voices).  Every test that builds an engine
    with a demoted row would otherwise stat the real venv under the user's
    Documents folder and start a real interpreter there.  With no install
    seen on disk there is nothing to recheck; a test of the recheck gives
    its own.
    """
    try:
        import tts.tts_engine as _te
        monkeypatch.setattr(_te, '_install_fingerprint',
                            lambda backend, required_pkg: '')
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _no_real_first_voice_check(monkeypatch):
    """A test's engine never starts the background first check of a voice.

    When the ladder picks a voice, the voices above it that nothing vouched for
    get one quiet check (TTSEngine._queue_first_check, #148).  A test that
    builds the real engine (tests/e2e/test_no_audio_heard_repro.py) would
    otherwise leave a job that, once quiet, probes a real voice venv and
    starts a real worker after the test's patches are gone (review rv_148 M3).
    tests/test_a_voice_above_piper_gets_its_first_check.py gives the real one
    back to its own engine.
    """
    try:
        import tts.tts_engine as _te
        monkeypatch.setattr(_te.TTSEngine, '_queue_first_check',
                            lambda self, *a, **k: None)
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _no_real_background_cut(monkeypatch):
    """An avatar a test uploads is never handed to the real background model.

    /upload/image cuts the background away through HARTOS's model
    (integrations/vision/bg_remove, #122).  For real, that asks model setup
    for 176 MB of weights and, once they are on the machine, loads and runs
    the network on every test upload, so what a test stores would depend on
    the machine.  Here no cut-out comes back, and the photo is stored as
    sent; a test of the cut gives its own remover.
    """
    try:
        from integrations.vision import bg_remove
        monkeypatch.setattr(bg_remove, 'remove_background', lambda src: None)
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _no_real_gender_question(request, monkeypatch):
    """An avatar a test uploads is never shown to the real image model.

    After answering, /upload/image asks the image model on a background
    thread whether the face is a man's or a woman's (#128,
    upload_routes._learn_avatar_gender).  For real, that is a request to
    whatever LLM this machine runs, so here the question is never asked.  A
    module that tests the question sets REAL_GENDER_QUESTION = True and gives
    its own model.
    """
    if not getattr(request.module, 'REAL_GENDER_QUESTION', False):
        try:
            from routes import upload_routes
            monkeypatch.setattr(upload_routes, '_learn_avatar_gender',
                                lambda path, avatar_id: None, raising=False)
        except Exception:
            pass
    yield


@pytest.fixture(autouse=True)
def _private_weights_cache(tmp_path, monkeypatch):
    """Point setup's weights cache at this test's tmp dir unless the test
    gave a home folder of its own.

    Setup removes the part-files a cut download left once a download has
    finished.  A test that fakes the download "finishing" while the home
    folder is the real one made that removal real: 2026-11-28 18:26 a run
    of test_gated_weights_say_they_need_a_key.py deleted the 12 part-files
    of the owner's own half-fetched Chatterbox weights.
    tests/test_a_cut_weight_download_is_not_downloaded.py pins it.
    """
    # ... and a test never fetches weights for real.  With the cache private
    # nothing reads as downloaded, so a test that reaches setup's weights
    # step without faking it would start a multi-gigabyte download into the
    # owner's real cache (2026-11-28 18:31-18:40: 4.6 GB of F5 part-files
    # from test_admin_models_lifecycle.py).  It fails here instead; a test
    # that fakes the hub replaces this.
    try:
        import huggingface_hub

        def no_download(repo_id, *args, **kwargs):
            raise RuntimeError(
                f"a test reached the Hugging Face hub for {repo_id!r}: "
                f"fake the weights step (tts.package_installer."
                f"_download_model_weights) or the hub download")

        monkeypatch.setattr(huggingface_hub, 'snapshot_download', no_download)
    except Exception:
        pass
    try:
        import tts.package_installer as pi
    except Exception:
        return
    real = getattr(pi, '_hf_cache_model_dir', None)
    if real is None:
        return

    def private(model_id):
        if _Path.home() == _THE_PERSONS_HOME:
            return (tmp_path / 'hf-cache'
                    / f'models--{model_id.replace("/", "--")}')
        return real(model_id)

    monkeypatch.setattr(pi, '_hf_cache_model_dir', private)


# ---------------------------------------------------------------------------
# Temp directory for config files (llama_config, etc.)
# ---------------------------------------------------------------------------

@pytest.fixture
def tmp_config_dir(tmp_path):
    """Provide an isolated temp directory for config files."""
    config_dir = tmp_path / ".nunba"
    config_dir.mkdir()
    return str(config_dir)


@pytest.fixture
def sample_llama_config(tmp_config_dir):
    """Write a sample llama_config.json and return the dir path."""
    config_file = os.path.join(tmp_config_dir, "llama_config.json")
    config = {
        "first_run": False,
        "auto_start_server": True,
        "selected_model_index": 0,
        "server_port": 8080,
        "use_gpu": False,
        "context_size": 8192,
        "cloud_provider": None,
        "cloud_model": None,
        "llm_mode": "local",
        "llama_cpp_build": None,
    }
    with open(config_file, "w") as f:
        json.dump(config, f, indent=2)
    return tmp_config_dir


# ---------------------------------------------------------------------------
# Mock LLM HTTP server (simulates llama.cpp /v1/* and /health)
# ---------------------------------------------------------------------------

class MockLLMHandler(BaseHTTPRequestHandler):
    """Minimal HTTP handler that mimics llama.cpp server endpoints."""

    def do_GET(self):
        if self.path == "/health":
            self._respond(200, {"status": "ok"})
        elif self.path == "/v1/models":
            self._respond(200, {
                "object": "list",
                "data": [{"id": "mock-model", "object": "model"}]
            })
        else:
            self._respond(404, {"error": "not found"})

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length else b""
        if self.path == "/v1/chat/completions":
            self._respond(200, {
                "choices": [
                    {"message": {"role": "assistant", "content": "Hello from mock LLM!"}}
                ]
            })
        else:
            self._respond(404, {"error": "not found"})

    def _respond(self, code, body_dict):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body_dict).encode())

    def log_message(self, *args):
        """Suppress log output during tests."""
        pass


@pytest.fixture
def mock_llm_server():
    """
    Start a mock LLM HTTP server on a random available port.

    Yields (host, port) tuple.  Server is shut down after the test.
    """
    server = HTTPServer(("127.0.0.1", 0), MockLLMHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield "127.0.0.1", port
    server.shutdown()


# ---------------------------------------------------------------------------
# Flask test client (lightweight -- avoids heavy main.py side-effects)
# ---------------------------------------------------------------------------

@pytest.fixture
def flask_app(tmp_path):
    """
    Create a minimal Flask app with chatbot_routes registered.

    This avoids importing main.py directly (which triggers argparse, logging,
    social init, etc.). Instead we create a bare Flask app and register only
    the chatbot routes.
    """
    from flask import Flask

    # Set required env vars before importing chatbot_routes
    os.environ.setdefault("HEVOLVE_DB_PATH", str(tmp_path / "test.db"))
    os.environ.setdefault("SOCIAL_RATE_LIMIT_DISABLED", "1")

    # Write minimal config.json and template.json that chatbot_routes expects
    config_json = tmp_path / "config.json"
    template_json = tmp_path / "template.json"
    config_json.write_text(json.dumps({"IP_ADDRESS": {}}))
    template_json.write_text(json.dumps({
        "abusive": ["Please be respectful."],
        "greet": ["Hello!"],
        "learn": ["What do you want to learn?"],
        "revise": ["What do you want to revise?"],
    }))

    app = Flask(__name__, static_folder=None)
    app.config["TESTING"] = True

    # Patch the config/template loading paths used by chatbot_routes
    # chatbot_routes uses script_dir to locate config.json/template.json.
    # We patch module-level variables after import.
    with patch.dict(os.environ, {
        "HEVOLVE_DB_PATH": str(tmp_path / "test.db"),
        "SOCIAL_RATE_LIMIT_DISABLED": "1",
    }):
        from routes import chatbot_routes as cr
        cr.register_routes(app)

    return app


@pytest.fixture
def client(flask_app):
    """Flask test client for making HTTP requests."""
    return flask_app.test_client()


# ---------------------------------------------------------------------------
# Auth token fixture (for endpoints that check auth)
# ---------------------------------------------------------------------------

@pytest.fixture
def auth_headers():
    """Return Authorization headers with a test API token."""
    token = "test-api-token-12345"
    # Set the env var so require_local_or_token accepts it
    os.environ["NUNBA_API_TOKEN"] = token
    yield {"Authorization": f"Bearer {token}"}
    os.environ.pop("NUNBA_API_TOKEN", None)
