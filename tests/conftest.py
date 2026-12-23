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


# ---------------------------------------------------------------------------
# HARTOS registers its half of Flask's table (social, uploads, agent engine,
# /api/v1/intelligence, ...) on a thread that `import main` only starts
# (main.py _start_hartos_bootstrap), so a request made as soon as main is
# imported finds Nunba's own routes alone and gets a 404 (CI run 47710153497:
# 4 social routes, no upload routes; run 49234278320 on macOS:
# /api/v1/intelligence/chat 404).  A test that needs HARTOS's routes waits
# until the bootstrap says it has finished, which it says even when a step
# failed; the bound is for a step that hangs, or a bootstrap that never
# starts.  Measured on the steward's desktop 2026-12-07: finished 11.3 s
# after `import main` (978 routes); 120 s leaves ten times that for a cold
# CI runner.
# ---------------------------------------------------------------------------
BOOTSTRAP_WAIT_S = 120


def hartos_bootstrap_unfinished():
    """'' once HARTOS's bootstrap has finished, else why it has not."""
    try:
        from hartos.hartos_bootstrap import is_bootstrap_complete
    except ImportError as e:
        return f'HARTOS bootstrap cannot be imported: {e}'
    deadline = time.monotonic() + BOOTSTRAP_WAIT_S
    while not is_bootstrap_complete():
        if time.monotonic() >= deadline:
            return f'HARTOS bootstrap not finished after {BOOTSTRAP_WAIT_S} s'
        time.sleep(0.25)
    return ''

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
# No test reads or writes the desktop vault of the home it runs in.
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _private_desktop_vault(tmp_path, monkeypatch):
    """Point the desktop vault's files (desktop/ai_key_vault.py: ai_keys.enc
    and vault.salt under ~/.nunba, fixed when the module is imported) at this
    test's tmp dir, and start the test with no vault object.

    A test that stores a key through a real route (the Providers page POST,
    journey J260) or saves a vault it built with patched paths
    (test_desktop_module TestAIKeyVault._make_vault puts the paths back
    before the vault saves) wrote the vault of whatever home the run had: on
    the owner's own home that replaces the owner's keys.  The folder is made
    only when a vault is.  HARTOS's vault, which holds in memory what the
    desktop vault hands over, is a fresh one per test as well, so a key one
    test typed (J260's dummy) is not another test's provider key.
    tests/test_tests_never_touch_the_real_vault.py pins it.
    """
    try:
        import desktop.ai_key_vault as vault
    except ImportError:
        return      # no vault module: no test can reach a vault either
    folder = tmp_path / 'desktop_vault'
    monkeypatch.setattr(vault, '_NUNBA_DIR', folder)
    monkeypatch.setattr(vault, '_VAULT_PATH', folder / 'ai_keys.enc')
    monkeypatch.setattr(vault, '_SALT_PATH', folder / 'vault.salt')
    monkeypatch.setattr(vault.AIKeyVault, '_instance', None)
    try:
        import hartos.ai_key_vault as hartos_vault
    except ImportError:
        return
    monkeypatch.setattr(hartos_vault.AIKeyVault, '_instance', None)
    monkeypatch.setattr(hartos_vault, '_instance', None)


# ---------------------------------------------------------------------------
# Fixtures a test asks for by name (none is autouse).
# ---------------------------------------------------------------------------

@pytest.fixture
def fresh_optional_imports():
    """HARTOS core.optional_import.reset_for_tests before and after the test,
    so a module the test puts into sys.modules, or takes out, is looked up
    rather than served from another test's cache (a registry one test
    resolved stayed cached, and a later test that injected a fake got the
    real one: rv_stepA finding 4).  Yields the same reset for a test that
    changes sys.modules part-way.  With no HARTOS on the path there is no
    registry to clear."""
    try:
        from core.optional_import import reset_for_tests
    except ImportError:
        def reset_for_tests():
            return None
    reset_for_tests()
    yield reset_for_tests
    reset_for_tests()


@pytest.fixture
def clean_auth_env(monkeypatch):
    """routes.auth as a fresh desktop has it: no local API token and none
    of the variables that let a request past the guard (NUNBA_CI,
    TRUSTED_PROXY, HARTOS_TRUSTED_ORIGINS), for a test of who a route lets
    in."""
    import routes.auth as auth
    monkeypatch.setattr(auth, 'API_TOKEN', '')
    for var in ('NUNBA_CI', 'TRUSTED_PROXY', 'HARTOS_TRUSTED_ORIGINS'):
        monkeypatch.delenv(var, raising=False)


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
def _no_real_audio_cpp_set_up(monkeypatch):
    """A test never fetches audio.cpp or points a real worker at it.

    The engine that speaks sets audio.cpp up at its start
    (TTSEngine._set_up_audio_cpp_voices), and a voice install takes the same
    step (audio_cpp.install).  A test run's home has no audio.cpp, but the
    voice venvs are the machine's, and the kokoro venv's eSpeak-ng would let
    the step fetch the server zip and the GGUF over the network and start a
    real worker and server (review rv_K1211 finding 3).  What audio_cpp found
    is forgotten per test.  tests/test_kokoro_speaks_through_audio_cpp.py
    gives the real ones back.
    """
    try:
        import tts.tts_engine as _te
        from tts import audio_cpp as _ac
        monkeypatch.setattr(_te.TTSEngine, '_set_up_audio_cpp_voices',
                            lambda self: None)
        monkeypatch.setattr(_ac, 'install', lambda backend: False)
        monkeypatch.setattr(_ac, '_FOUND', {})
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _no_handshake_verdict_from_another_test():
    """Each test starts with no voice handshake verdict kept.

    tts_handshake keeps each (voice, language) verdict for the process, and
    the TTS ladder reads it (is_verified_backend / is_known_failed): a voice
    one test failed is left out of what a later test's ladder picks, in any
    file.  Copies of this reset in single files protected only the file that
    had last failed on CI (Sathish's review of #98 and #108, 12 Dec).  A test
    that seeds a verdict does it in its body, after this has run.  Uses the
    public invalidate(): retry()'s docstring asks callers to keep out of
    _cache.
    """
    try:
        from tts import tts_handshake
        tts_handshake.invalidate()
    except Exception:
        pass
    yield


def _speaker_stand_in(wav_path):
    """Stands in for tts.tts_handshake._play_locally: keeps the file it was
    asked to play and plays nothing."""
    _speaker_stand_in.played.append(wav_path)


_speaker_stand_in.played = []


@pytest.fixture(autouse=True)
def _no_real_speaker(request, monkeypatch):
    """A test's handshake never plays the greeting on the machine's speaker.

    A handshake that passes plays "Hey, I'm Nunba. Can you hear me?" on the
    default output device (tts/tts_handshake.py _play_locally, sounddevice,
    not blocking).  About 20 test files reach run_handshake and three
    replaced the player, so on 10 Dec 2026 the owner heard the line stutter
    on his speakers three times, once per Nunba TTS pytest run: each new
    play cut the one before it.

    The stand-in is put on the module and left there, not taken off when the
    test ends: an install checks its voice on a background thread
    (TTSEngine._bg_install) that can finish after its test, when a patch
    undone at teardown would have given the real player back.  A test's own
    monkeypatch of _play_locally still wins inside that test.  Yields the
    list of files this test would have played.  A module that checks the
    player itself, with sounddevice.play replaced by its own double, sets
    REAL_SPEAKER_PATH = True (tests/journey/test_J212_real_engine_handshake.py).
    tests/test_no_test_plays_on_the_real_speaker.py pins it.
    """
    try:
        import tts.tts_handshake as hs
    except Exception:
        yield _speaker_stand_in.played      # no handshake module, no player
        return
    if hs._play_locally is not _speaker_stand_in:
        _speaker_stand_in.real = hs._play_locally
        hs._play_locally = _speaker_stand_in
    del _speaker_stand_in.played[:]
    if getattr(request.module, 'REAL_SPEAKER_PATH', False):
        monkeypatch.setattr(hs, '_play_locally', _speaker_stand_in.real)
    yield _speaker_stand_in.played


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
# A test's chat turn is never answered from another test's run.
# ---------------------------------------------------------------------------

def _forget_chat_turns():
    cr = sys.modules.get('routes.chatbot_routes')
    lock = getattr(cr, '_RUNNING_TURNS_LOCK', None)
    if lock is None:
        return
    with lock:
        cr._RUNNING_TURNS.clear()
        cr._FINISHED_TURNS.clear()


@pytest.fixture(autouse=True)
def _no_chat_turn_from_another_test():
    """Each test starts and ends with no chat turn running or answered.

    /chat answers a turn whose (user_id, request_id) is still running, or
    answered within the page's give-up window (180 s), from that run instead
    of running it again (routes/chatbot_routes._chat_turn, a45e5451).  Tests
    send fixed ids, so a test got an earlier test's reply and its own
    stand-in for HARTOS was never called: CI run 47710153497 (Nunba
    621236ec) failed 79 tests that way in test_reel_attachments_passthrough,
    test_a_video_turn_shows_the_face_without_the_camera and
    test_the_chat_reply_names_its_persona.
    """
    _forget_chat_turns()
    yield
    _forget_chat_turns()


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
