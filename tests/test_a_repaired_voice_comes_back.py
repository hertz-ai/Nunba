"""A demoted voice whose install was repaired gets its place back.

Live 28 Nov 2026 (gui_app.log, tts_state.json): kokoro's worker died at
10:54:56 for a missing package, the voice was demoted for 7 days at 10:55:05,
and at 10:55:11 the worker's own repair installed the package.  Nothing read
the repair.  ``from kokoro import KPipeline`` worked in its venv that evening
and the voice had still never spoken on the machine.

What is pinned (the review's three conditions):
  * a voice comes back only when its package IMPORTS in its own venv; files
    on disk alone only earn the check;
  * one install earns one fresh chance, across restarts too;
  * a voice that ever spoke here, or that waits for a key, is left alone.

No venv is read and no interpreter is started: the two questions the engine
asks (what is on disk, does it import) are answered by the test.
"""
import json
import os
import sys
import threading
import time

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import tts.tts_engine as te  # noqa: E402
from tts.tts_engine import BACKEND_KOKORO, TTSEngine  # noqa: E402


@pytest.fixture
def state_path(tmp_path, monkeypatch):
    p = tmp_path / 'tts_state.json'
    monkeypatch.setattr(te, '_get_tts_state_path', lambda: str(p))
    return p


class _Machine:
    """What is on disk for each voice, and whether it imports."""

    def __init__(self, monkeypatch):
        self.on_disk = {}
        self.imports = {}
        self.probed = []
        monkeypatch.setattr(te, '_install_fingerprint',
                            lambda backend, required: self.on_disk.get(backend, ''))
        monkeypatch.setattr(te, '_probe_backend_runnable', self._probe)
        monkeypatch.setattr(TTSEngine, '_get_required_package',
                            classmethod(lambda cls, backend: backend))

    def _probe(self, backend, required):
        self.probed.append(backend)
        return self.imports.get(backend, False)


@pytest.fixture
def machine(monkeypatch):
    return _Machine(monkeypatch)


def _demoted_row(state_path, backend=BACKEND_KOKORO, successes=0, **extra):
    now = time.time()
    row = {'first_demoted_at': now - 60, 'expires_at': now + 7 * 86400,
           'failures_at_demotion': 1}
    row.update(extra)
    record = {backend: {'failures': 1}}
    if successes:
        record[backend]['successes'] = successes
    state_path.write_text(json.dumps({
        'schema': te._TTS_STATE_SCHEMA, 'updated_at': now,
        'demoted': {backend: row}, 'spoken_languages': [],
        'voice_record': record}), encoding='utf-8')


def _engine():
    engine = TTSEngine(auto_init=False)
    _settle(engine)
    return engine


def _settle(engine):
    for thread in threading.enumerate():
        if thread.name == 'tts-repaired-voice-recheck':
            thread.join(timeout=10)
    assert engine._recheck_running is False


def _on_file(state_path):
    return json.loads(state_path.read_text(encoding='utf-8'))


def test_a_repaired_voice_is_back_on_the_ladder_at_the_next_start(
        state_path, machine):
    _demoted_row(state_path)
    machine.on_disk[BACKEND_KOKORO] = 'install-1'
    machine.imports[BACKEND_KOKORO] = True
    engine = _engine()
    assert not engine._is_demoted(BACKEND_KOKORO)
    assert engine._consecutive_failures[BACKEND_KOKORO] == 0
    saved = _on_file(state_path)
    assert BACKEND_KOKORO not in saved['demoted']
    assert saved['lifted_on'] == {BACKEND_KOKORO: 'install-1'}


def test_files_on_disk_that_do_not_import_keep_the_voice_out(
        state_path, machine):
    _demoted_row(state_path)
    machine.on_disk[BACKEND_KOKORO] = 'install-1'
    machine.imports[BACKEND_KOKORO] = False
    engine = _engine()
    assert engine._is_demoted(BACKEND_KOKORO)
    assert _on_file(state_path)['demoted'][BACKEND_KOKORO]['probed_on'] == 'install-1'


def test_the_same_broken_install_is_checked_once_across_restarts(
        state_path, machine):
    _demoted_row(state_path)
    machine.on_disk[BACKEND_KOKORO] = 'install-1'
    _engine()
    _engine()
    engine = _engine()
    engine._recheck_repaired_voices()
    _settle(engine)
    assert machine.probed == [BACKEND_KOKORO]


def test_a_changed_install_is_checked_again(state_path, machine):
    _demoted_row(state_path, probed_on='install-1')
    machine.on_disk[BACKEND_KOKORO] = 'install-2'
    machine.imports[BACKEND_KOKORO] = True
    engine = _engine()
    assert machine.probed == [BACKEND_KOKORO]
    assert not engine._is_demoted(BACKEND_KOKORO)


def test_a_repair_during_the_run_is_seen_where_the_ladder_skips_the_voice(
        state_path, machine):
    _demoted_row(state_path)
    engine = _engine()                      # nothing on disk yet
    assert machine.probed == [] and engine._is_demoted(BACKEND_KOKORO)
    machine.on_disk[BACKEND_KOKORO] = 'install-1'   # the worker's repair
    machine.imports[BACKEND_KOKORO] = True
    engine._recheck_repaired_voices()
    _settle(engine)
    assert not engine._is_demoted(BACKEND_KOKORO)


def test_a_voice_that_came_back_and_failed_again_waits_for_a_new_install(
        state_path, machine):
    _demoted_row(state_path)
    machine.on_disk[BACKEND_KOKORO] = 'install-1'
    machine.imports[BACKEND_KOKORO] = True
    engine = _engine()
    assert not engine._is_demoted(BACKEND_KOKORO)
    for _ in range(3):                      # it imports and cannot speak
        engine._record_backend_failure(BACKEND_KOKORO)
    assert engine._is_demoted(BACKEND_KOKORO)
    assert _on_file(state_path)['demoted'][BACKEND_KOKORO]['probed_on'] == 'install-1'
    machine.probed.clear()
    again = _engine()                       # next start, same install
    assert machine.probed == [] and again._is_demoted(BACKEND_KOKORO)
    machine.on_disk[BACKEND_KOKORO] = 'install-2'
    after_reinstall = _engine()
    assert machine.probed == [BACKEND_KOKORO]
    assert not after_reinstall._is_demoted(BACKEND_KOKORO)


def test_a_voice_that_ever_spoke_here_is_left_to_its_own_rules(
        state_path, machine):
    _demoted_row(state_path, successes=4)
    machine.on_disk[BACKEND_KOKORO] = 'install-1'
    machine.imports[BACKEND_KOKORO] = True
    engine = _engine()
    assert machine.probed == [] and engine._is_demoted(BACKEND_KOKORO)


def test_a_voice_waiting_for_a_key_is_not_rechecked(state_path, machine):
    _demoted_row(state_path, needs_key='HF_TOKEN')
    machine.on_disk[BACKEND_KOKORO] = 'install-1'
    machine.imports[BACKEND_KOKORO] = True
    engine = _engine()
    assert machine.probed == [] and engine._is_demoted(BACKEND_KOKORO)


def test_nothing_on_disk_starts_no_check(state_path, machine):
    _demoted_row(state_path)
    engine = _engine()
    assert machine.probed == [] and engine._is_demoted(BACKEND_KOKORO)


def test_the_check_does_not_hold_up_the_start(state_path, machine):
    _demoted_row(state_path)
    machine.on_disk[BACKEND_KOKORO] = 'install-1'
    release = threading.Event()

    def slow_probe(backend, required):
        release.wait(timeout=10)
        return True
    te._probe_backend_runnable = slow_probe          # monkeypatched by `machine`
    started = time.monotonic()
    engine = TTSEngine(auto_init=False)
    took = time.monotonic() - started
    still_out = engine._is_demoted(BACKEND_KOKORO)
    release.set()
    _settle(engine)
    assert took < 5 and still_out
    assert not engine._is_demoted(BACKEND_KOKORO)
