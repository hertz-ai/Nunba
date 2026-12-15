"""A demoted voice whose install was repaired is checked again, once.

Live 28 Nov 2026 (gui_app.log, tts_state.json): kokoro's worker died at
10:54:56 for a missing package, the voice was demoted for 7 days at 10:55:05,
and at 10:55:11 the worker's own repair installed the package.  Nothing read
the repair.  ``from kokoro import KPipeline`` worked in its venv that evening
and the voice had still never spoken on the machine.

What is pinned (the design review's conditions and the review of dce16a75):
  * only the engine that speaks rechecks; a throwaway TTSEngine (one is
    built on every model load) rechecks nothing and writes nothing;
  * a voice comes back only through the one existing way a voice is ever
    cleared, _check_and_heal's real synthesis; files on disk earn the check,
    an import alone lifts nothing;
  * one install earns one check, across restarts too, and the install is
    read AFTER the check (the check writes into the package folder);
  * a voice that ever spoke here, or that waits for a key, is left alone.

The venv is a real folder tree under tmp_path (NUNBA_VENV_ROOT_OVERRIDE), so
the engine's own reading of what is on disk runs.  No interpreter is started
and nothing is synthesised: "does it import" and "did the synthesis pass"
are answered by the test.
"""
import json
import os
import sys
import threading
import time
import types

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import tts.backend_venv as bv  # noqa: E402
import tts.tts_engine as te  # noqa: E402
import tts.tts_handshake as hs  # noqa: E402
from tts.tts_engine import BACKEND_KOKORO, TTSEngine  # noqa: E402

_REAL_FINGERPRINT = te._install_fingerprint
_REAL_PROBE = te._probe_backend_runnable


class _Machine:
    """One machine: a venv folder for kokoro, and the two answers a check
    needs (does the package import, does a synthesis pass)."""

    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path / 'venvs'
        self.root.mkdir()
        self.imports = False
        self.speaks = False
        self.probed = []
        self.synthesised = []
        self.spoken_in = []
        monkeypatch.setenv('NUNBA_VENV_ROOT_OVERRIDE', str(self.root))
        bv._reset_cache_for_tests()
        # conftest hides the real voice venvs; this file gives its own tree.
        monkeypatch.setattr(te, '_install_fingerprint', _REAL_FINGERPRINT)
        monkeypatch.setattr(te, '_probe_backend_runnable', self._probe)
        monkeypatch.setattr(hs, 'retry', self._handshake)
        monkeypatch.setattr(te, '_catalog_row', lambda backend: (None, None))
        # A machine with a GPU and room on it; the cases that say otherwise
        # replace _vram_allows.
        monkeypatch.setattr(TTSEngine, '_ensure_hw_detected',
                            lambda self: setattr(self, 'has_gpu', True))
        monkeypatch.setattr(TTSEngine, '_vram_allows', lambda self, b: True)
        monkeypatch.setattr(te, '_engine', None)
        with TTSEngine._auto_install_lock:
            TTSEngine._auto_install_failed.discard(BACKEND_KOKORO)
            TTSEngine._auto_install_pending.discard(BACKEND_KOKORO)

    def install(self, layout='windows'):
        """Put (or touch) the kokoro package folder in its venv."""
        site = (self.root / 'kokoro' / 'Lib' / 'site-packages'
                if layout == 'windows' else
                self.root / 'kokoro' / 'lib' / 'python3.12' / 'site-packages')
        pkg = site / 'kokoro'
        pkg.mkdir(parents=True, exist_ok=True)
        stamp = pkg / f'installed_{len(list(pkg.iterdir()))}'
        stamp.write_text('x', encoding='utf-8')
        later = time.time() + len(list(pkg.iterdir()))
        os.utime(pkg, (later, later))
        return pkg

    def _probe(self, backend, required):
        self.probed.append(backend)
        return self.imports

    def _handshake(self, engine, backend, **kwargs):
        self.synthesised.append(backend)
        self.spoken_in.append(kwargs.get('lang'))
        return types.SimpleNamespace(
            ok=self.speaks, n_bytes=4096 if self.speaks else 0,
            err='' if self.speaks else 'no audio', elapsed_s=0.1)


@pytest.fixture
def state_path(tmp_path, monkeypatch):
    p = tmp_path / 'tts_state.json'
    monkeypatch.setattr(te, '_get_tts_state_path', lambda: str(p))
    return p


@pytest.fixture
def machine(tmp_path, monkeypatch, state_path):
    m = _Machine(tmp_path, monkeypatch)
    yield m
    bv._reset_cache_for_tests()
    with TTSEngine._auto_install_lock:
        TTSEngine._auto_install_failed.discard(BACKEND_KOKORO)
        TTSEngine._auto_install_pending.discard(BACKEND_KOKORO)


def _demoted_row(state_path, successes=0, **extra):
    now = time.time()
    row = {'first_demoted_at': now - 60, 'expires_at': now + 7 * 86400,
           'failures_at_demotion': 1}
    row.update(extra)
    record = {BACKEND_KOKORO: {'failures': 1}}
    if successes:
        record[BACKEND_KOKORO]['successes'] = successes
    state_path.write_text(json.dumps({
        'schema': te._TTS_STATE_SCHEMA, 'updated_at': now,
        'demoted': {BACKEND_KOKORO: row}, 'spoken_languages': [],
        'voice_record': record}), encoding='utf-8')


def _settle(engine):
    for thread in threading.enumerate():
        if thread.name == 'tts-repaired-voice-recheck':
            thread.join(timeout=20)
    assert engine._recheck_running is False


def _start(monkeypatch):
    """The app starting: the one engine that speaks, as get_tts_engine makes
    it (a fresh process each time: this run's failed mark is gone)."""
    monkeypatch.setattr(te, '_engine', None)
    with TTSEngine._auto_install_lock:
        TTSEngine._auto_install_failed.discard(BACKEND_KOKORO)
    engine = te.get_tts_engine(auto_init=False)
    _settle(engine)
    return engine


def _on_file(state_path):
    return json.loads(state_path.read_text(encoding='utf-8'))


def test_a_repaired_voice_that_speaks_is_back_at_the_next_start(
        state_path, machine, monkeypatch):
    _demoted_row(state_path)
    machine.install()
    machine.imports = machine.speaks = True
    engine = _start(monkeypatch)
    assert machine.synthesised == [BACKEND_KOKORO]
    assert not engine._is_demoted(BACKEND_KOKORO)
    saved = _on_file(state_path)
    assert BACKEND_KOKORO not in saved['demoted']
    assert saved['lifted_on'][BACKEND_KOKORO]


def test_an_import_alone_lifts_nothing(state_path, machine, monkeypatch):
    """It imports and its synthesis does not pass: still demoted."""
    _demoted_row(state_path)
    machine.install()
    machine.imports, machine.speaks = True, False
    engine = _start(monkeypatch)
    assert machine.synthesised == [BACKEND_KOKORO]
    assert engine._is_demoted(BACKEND_KOKORO)
    assert _on_file(state_path)['demoted'][BACKEND_KOKORO]['probed_on']


def test_files_that_do_not_import_are_not_synthesised(
        state_path, machine, monkeypatch):
    _demoted_row(state_path)
    machine.install()
    engine = _start(monkeypatch)
    assert machine.probed == [BACKEND_KOKORO] and machine.synthesised == []
    assert engine._is_demoted(BACKEND_KOKORO)


def test_the_same_broken_install_is_checked_once_across_restarts(
        state_path, machine, monkeypatch):
    _demoted_row(state_path)
    machine.install()
    _start(monkeypatch)
    _start(monkeypatch)
    engine = _start(monkeypatch)
    engine._recheck_repaired_voices()
    _settle(engine)
    assert machine.probed == [BACKEND_KOKORO]


def test_a_changed_install_is_checked_again(state_path, machine, monkeypatch):
    _demoted_row(state_path)
    machine.install()
    _start(monkeypatch)                       # broken: recorded
    machine.install()                         # pip ran again in that venv
    machine.imports = machine.speaks = True
    engine = _start(monkeypatch)
    assert machine.probed == [BACKEND_KOKORO] * 2
    assert not engine._is_demoted(BACKEND_KOKORO)


def test_a_repair_during_the_run_is_seen_where_the_ladder_skips_the_voice(
        state_path, machine, monkeypatch):
    _demoted_row(state_path)
    engine = _start(monkeypatch)              # nothing on disk yet
    assert machine.probed == [] and engine._is_demoted(BACKEND_KOKORO)
    machine.install()                         # the worker's own repair
    machine.imports = machine.speaks = True
    engine._recheck_repaired_voices()
    _settle(engine)
    assert not engine._is_demoted(BACKEND_KOKORO)


def test_the_install_is_read_after_the_check(state_path, machine, monkeypatch):
    """The check writes into the package folder (__pycache__); what is
    recorded is the folder as the check left it, or the next start would
    read that as a new install and check a broken one again."""
    _demoted_row(state_path)
    pkg = machine.install()
    real_probe = machine._probe

    def probe_that_writes(backend, required):
        (pkg / '__pycache__').mkdir(exist_ok=True)
        later = time.time() + 500
        os.utime(pkg, (later, later))
        return real_probe(backend, required)
    monkeypatch.setattr(te, '_probe_backend_runnable', probe_that_writes)
    _start(monkeypatch)
    _start(monkeypatch)
    assert machine.probed == [BACKEND_KOKORO]


def test_a_voice_that_came_back_and_failed_again_waits_for_a_new_install(
        state_path, machine, monkeypatch):
    _demoted_row(state_path)
    machine.install()
    machine.imports = machine.speaks = True
    engine = _start(monkeypatch)
    assert not engine._is_demoted(BACKEND_KOKORO)
    for _ in range(3):                        # it stops speaking on real lines
        engine._record_backend_failure(BACKEND_KOKORO)
    assert engine._is_demoted(BACKEND_KOKORO)
    assert _on_file(state_path)['demoted'][BACKEND_KOKORO]['probed_on']
    machine.probed.clear()
    again = _start(monkeypatch)               # next start, same install
    assert machine.probed == [] and again._is_demoted(BACKEND_KOKORO)
    machine.install()
    after_reinstall = _start(monkeypatch)
    assert machine.probed == [BACKEND_KOKORO]
    assert not after_reinstall._is_demoted(BACKEND_KOKORO)


def test_a_throwaway_engine_rechecks_nothing_and_writes_nothing(
        state_path, machine, monkeypatch):
    """models/orchestrator.py builds a TTSEngine on every model load.  Its
    copy of the state is stale; a recheck there would write that copy over
    the running engine's (review of dce16a75)."""
    _demoted_row(state_path)
    machine.install()
    machine.imports = machine.speaks = True
    before = state_path.read_text(encoding='utf-8')
    throwaway = TTSEngine(auto_init=False)
    throwaway._recheck_repaired_voices()
    _settle(throwaway)
    assert machine.probed == [] and machine.synthesised == []
    assert throwaway._is_demoted(BACKEND_KOKORO)
    assert state_path.read_text(encoding='utf-8') == before


def test_a_voice_that_ever_spoke_here_is_left_to_its_own_rules(
        state_path, machine, monkeypatch):
    _demoted_row(state_path, successes=4)
    machine.install()
    machine.imports = machine.speaks = True
    engine = _start(monkeypatch)
    assert machine.probed == [] and engine._is_demoted(BACKEND_KOKORO)


def test_a_voice_waiting_for_a_key_is_not_rechecked(
        state_path, machine, monkeypatch):
    _demoted_row(state_path, needs_key='HF_TOKEN')
    machine.install()
    machine.imports = machine.speaks = True
    engine = _start(monkeypatch)
    assert machine.probed == [] and engine._is_demoted(BACKEND_KOKORO)


def test_a_voice_with_no_gpu_room_is_looked_at_again_later(
        state_path, machine, monkeypatch):
    _demoted_row(state_path)
    machine.install()
    machine.imports = machine.speaks = True
    monkeypatch.setattr(te, '_get_engine_capabilities',
                        lambda backend=None: {'vram_gb': 3.0})
    monkeypatch.setattr(TTSEngine, '_vram_allows', lambda self, b: False)
    engine = _start(monkeypatch)
    engine.has_gpu = True
    assert machine.probed == [] and engine._is_demoted(BACKEND_KOKORO)
    assert 'probed_on' not in _on_file(state_path)['demoted'][BACKEND_KOKORO]
    monkeypatch.setattr(TTSEngine, '_vram_allows', lambda self, b: True)
    engine._recheck_repaired_voices()
    _settle(engine)
    assert not engine._is_demoted(BACKEND_KOKORO)


@pytest.mark.parametrize('layout', ['windows', 'posix'])
def test_the_install_is_read_from_either_venv_layout(
        state_path, machine, monkeypatch, layout):
    assert te._install_fingerprint(BACKEND_KOKORO, 'kokoro') == ''
    machine.install(layout)
    first = te._install_fingerprint(BACKEND_KOKORO, 'kokoro')
    machine.install(layout)
    assert first and te._install_fingerprint(BACKEND_KOKORO, 'kokoro') != first


def test_the_check_does_not_hold_up_the_start(state_path, machine, monkeypatch):
    _demoted_row(state_path)
    machine.install()
    machine.speaks = True
    release = threading.Event()

    def slow_probe(backend, required):
        release.wait(timeout=10)
        return True
    monkeypatch.setattr(te, '_probe_backend_runnable', slow_probe)
    monkeypatch.setattr(te, '_engine', None)
    started = time.monotonic()
    engine = te.get_tts_engine(auto_init=False)
    took = time.monotonic() - started
    still_out = engine._is_demoted(BACKEND_KOKORO)
    release.set()
    _settle(engine)
    assert took < 5 and still_out
    assert not engine._is_demoted(BACKEND_KOKORO)


@pytest.mark.parametrize('desktop, voice_lists, checked_in', [
    ('ta', {'en'}, 'en'),               # a Tamil desktop, an English voice
    ('en', {'en'}, 'en'),
    ('ta', {'ta', 'hi'}, 'ta'),         # the voice speaks the desktop's own
    ('ta', {'fr', 'de'}, 'de'),         # no English either: one it does list
    ('ta', set(), 'ta'),                # languages not known: as before
    # Assamese and Maithili have no test phrase; Bengali has one.  Without
    # this the handshake would read its English greeting in an Assamese
    # voice and pass on bytes and duration (review of 733f7ff9).
    ('en', {'as', 'mai', 'bn'}, 'bn'),
    ('en', {'as', 'mai'}, 'en'),        # no phrase for any: as before
])
def test_the_check_is_in_a_language_the_voice_speaks(
        state_path, machine, monkeypatch, desktop, voice_lists, checked_in):
    """A Tamil desktop tested kokoro with a Tamil greeting and spent the
    repaired install's one check on a language kokoro does not speak."""
    _demoted_row(state_path)
    machine.install()
    machine.imports = machine.speaks = True
    monkeypatch.setattr(te, '_get_engine_capabilities',
                        lambda backend=None: {'languages': voice_lists})
    monkeypatch.setattr(te, '_engine', None)
    engine = te.get_tts_engine(auto_init=False)
    _settle(engine)
    machine.spoken_in.clear()
    engine._language = desktop
    engine._check_and_heal(BACKEND_KOKORO)
    assert machine.spoken_in == [checked_in]


# Owner 2026-12-11: kokoro is set up to speak through audio.cpp (tts/audio_cpp.py).
# Its demotion (here until 13 Dec, 4 failures) was earned on its Python pipeline,
# so the new set-up is an install change (_install_fingerprint carries its stamp)
# and earns the one check, even for a voice that spoke here (203 lines on the
# owner's desktop): the same record, so once per set-up, across restarts, and a
# voice lifted on it and demoted again waits for the next one.

@pytest.fixture
def audio_cpp_set_up(monkeypatch):
    from tts import audio_cpp
    stamp = {'now': 'S1'}
    monkeypatch.setattr(audio_cpp, 'installed_stamp',
                        lambda b: stamp['now'] if b == BACKEND_KOKORO else '')
    return stamp


def test_a_voice_that_spoke_here_is_checked_once_when_audio_cpp_is_set_up(
        state_path, machine, monkeypatch, audio_cpp_set_up):
    _demoted_row(state_path, successes=203)
    machine.install()
    machine.imports = True
    engine = _start(monkeypatch)
    assert machine.synthesised == [BACKEND_KOKORO]
    assert engine._is_demoted(BACKEND_KOKORO)
    assert '|audiocpp:S1' in _on_file(state_path)['demoted'][BACKEND_KOKORO]['probed_on']
    _start(monkeypatch)                          # the same set-up: not again
    assert machine.synthesised == [BACKEND_KOKORO]
    audio_cpp_set_up['now'] = 'S2'               # fetched again: checked again
    _start(monkeypatch)
    assert machine.synthesised == [BACKEND_KOKORO, BACKEND_KOKORO]


def test_a_voice_that_spoke_here_and_passes_on_audio_cpp_is_back(
        state_path, machine, monkeypatch, audio_cpp_set_up):
    _demoted_row(state_path, successes=203)
    machine.install()
    machine.imports = machine.speaks = True
    engine = _start(monkeypatch)
    assert not engine._is_demoted(BACKEND_KOKORO)
    assert BACKEND_KOKORO not in _on_file(state_path)['demoted']


def test_lifted_on_audio_cpp_and_demoted_again_waits_for_the_next_set_up(
        state_path, machine, monkeypatch, audio_cpp_set_up):
    """Review rv_K1211 finding 2: not lifted again at every start."""
    _demoted_row(state_path, successes=203)
    machine.install()
    machine.imports = machine.speaks = True
    engine = _start(monkeypatch)
    assert not engine._is_demoted(BACKEND_KOKORO)
    for _ in range(3):                           # it stops speaking on real lines
        engine._record_backend_failure(BACKEND_KOKORO)
    assert engine._is_demoted(BACKEND_KOKORO)
    machine.synthesised.clear()
    again = _start(monkeypatch)                  # next start, same set-up
    assert machine.synthesised == [] and again._is_demoted(BACKEND_KOKORO)


def test_a_voice_that_spoke_here_with_no_new_set_up_is_still_left_alone(
        state_path, machine, monkeypatch, audio_cpp_set_up):
    """The audio.cpp set-up it was checked on is on file: its venv changing
    (the check writes __pycache__ there) does not earn another check."""
    machine.install()
    seen = f"{te._venv_install_fingerprint(BACKEND_KOKORO, 'kokoro')}|audiocpp:S1"
    _demoted_row(state_path, successes=203, probed_on=seen)
    machine.install()                            # the venv changes after it
    machine.imports = True
    _start(monkeypatch)
    assert machine.synthesised == []


def _on_audio_cpp_with_a_broken_package(monkeypatch):
    """Kokoro set up to speak through audio.cpp, and its venv's 'kokoro' does not
    import: the engine's own probe runs (not the machine's stand-in)."""
    from tts import audio_cpp
    monkeypatch.setattr(te, '_probe_backend_runnable', _REAL_PROBE)
    monkeypatch.setattr(bv, 'is_venv_healthy', lambda engine_id, probe_module=None: False)
    monkeypatch.setattr(audio_cpp, 'runtime',
                        lambda b: {'server': 'audiocpp_server.exe'} if b == BACKEND_KOKORO else None)


def test_a_voice_on_audio_cpp_whose_package_does_not_import_is_checked_and_comes_back(
        state_path, machine, monkeypatch, audio_cpp_set_up):
    """Live on build #48 (13 Dec 13:51:23, #265): kokoro was set up on audio.cpp,
    the recheck stopped at the venv import ('kokoro stays demoted: kokoro is on
    disk in its venv and does not import'), and kokoro never spoke again."""
    _on_audio_cpp_with_a_broken_package(monkeypatch)
    _demoted_row(state_path, successes=203)
    machine.install()
    machine.speaks = True
    engine = _start(monkeypatch)
    assert machine.synthesised == [BACKEND_KOKORO]
    assert not engine._is_demoted(BACKEND_KOKORO)
    assert BACKEND_KOKORO not in _on_file(state_path)['demoted']


def test_a_voice_on_audio_cpp_is_runnable_without_its_package(
        state_path, machine, monkeypatch, audio_cpp_set_up):
    """The ladder's own question (_can_run_backend, through the same probe):
    without this, kokoro stays off the ladder after every restart."""
    _on_audio_cpp_with_a_broken_package(monkeypatch)
    # This test's own copy of the class-wide cache, CUDA known to work: kokoro's
    # 0.2 GB GPU row asks for CUDA, and nothing here leaks into later tests
    # (review rv_265b N1; the pattern of test_f5_is_judged_by_its_own_venv).
    monkeypatch.setattr(TTSEngine, '_import_check_cache', {'_torch_cuda': True})
    engine = TTSEngine(auto_init=False)
    assert engine._can_run_backend(BACKEND_KOKORO)


@pytest.mark.parametrize('cuda_torch', [False, True])
def test_a_voice_on_audio_cpp_needs_no_cuda_torch_and_no_room_on_the_card(
        state_path, machine, monkeypatch, audio_cpp_set_up, cuda_torch):
    """rv_5c80 C-2: audio.cpp speaks without torch and without the GPU's room,
    yet kokoro's catalog row asks for VRAM, so the ladder's own check still
    asked for CUDA torch (a machine without it never gets kokoro back) and
    for room on the card (a full card asked the lifecycle to unload a model
    for a voice that needs none).  With CUDA torch the old check reached the
    room question, so that case pins "no room asked" (rv_71f0 F2)."""
    _on_audio_cpp_with_a_broken_package(monkeypatch)
    # This test's own copy of the cache.
    monkeypatch.setattr(TTSEngine, '_import_check_cache', {'_torch_cuda': cuda_torch})
    asked = []
    monkeypatch.setattr(TTSEngine, '_vram_allows',
                        lambda self, backend: asked.append(backend) or False)
    engine = TTSEngine(auto_init=False)
    assert engine._can_run_backend(BACKEND_KOKORO)
    assert asked == [], 'no room asked of the card for a voice that uses none'


def _a_card(monkeypatch, card):
    """'no GPU', or 'a full card' (every room question answered no, and
    recorded)."""
    asked = []
    if card == 'no GPU':
        monkeypatch.setattr(TTSEngine, '_ensure_hw_detected',
                            lambda self: setattr(self, 'has_gpu', False))
    else:
        monkeypatch.setattr(TTSEngine, '_vram_allows',
                            lambda self, backend: asked.append(backend) or False)
    return asked


@pytest.mark.parametrize('card', ['no GPU', 'a full card'])
def test_a_demoted_voice_on_audio_cpp_is_rechecked_whatever_the_card(
        state_path, machine, monkeypatch, audio_cpp_set_up, card):
    """rv_71f0 F1: the recheck at start gated on the catalog row's GPU memory,
    so with no GPU a demoted kokoro set up on audio.cpp stayed Piper until
    the 7-day expiry, and on a full card it asked the lifecycle for room
    (an unload) for a voice that runs on the CPU."""
    _on_audio_cpp_with_a_broken_package(monkeypatch)
    asked = _a_card(monkeypatch, card)
    _demoted_row(state_path, successes=203)
    machine.install()
    machine.speaks = True
    engine = _start(monkeypatch)
    assert machine.synthesised == [BACKEND_KOKORO]
    assert not engine._is_demoted(BACKEND_KOKORO)
    assert asked == []


@pytest.mark.parametrize('card', ['no GPU', 'a full card'])
def test_a_demoted_voice_on_audio_cpp_is_healed_whatever_the_card(
        state_path, machine, monkeypatch, audio_cpp_set_up, card):
    """rv_71f0 F1, the second reader: the heal the ladder runs for a demoted
    voice (_try_auto_install_backend) answered False with no GPU and asked
    for room on a full card."""
    _on_audio_cpp_with_a_broken_package(monkeypatch)
    machine.install()
    seen = f"{te._venv_install_fingerprint(BACKEND_KOKORO, 'kokoro')}|audiocpp:S1"
    _demoted_row(state_path, successes=203, probed_on=seen)
    engine = _start(monkeypatch)                 # this set-up was checked: no recheck
    assert machine.synthesised == []
    asked = _a_card(monkeypatch, card)
    machine.speaks = True
    assert engine._try_auto_install_backend(BACKEND_KOKORO) is True
    for thread in threading.enumerate():
        if thread.name == f'tts-heal-{BACKEND_KOKORO}':
            thread.join(timeout=20)
    assert machine.synthesised == [BACKEND_KOKORO]
    assert not engine._is_demoted(BACKEND_KOKORO)
    assert asked == []


def _kokoro_on_audio_cpp(monkeypatch, on_audio_cpp):
    from tts import audio_cpp
    monkeypatch.setattr(audio_cpp, 'runtime',
                        lambda b: {'server': 'audiocpp_server.exe'}
                        if on_audio_cpp and b == BACKEND_KOKORO else None)


@pytest.mark.parametrize('on_audio_cpp', [True, False])
def test_a_voice_on_audio_cpp_fits_a_full_card(
        state_path, machine, monkeypatch, on_audio_cpp):
    """rv_4f30 B-F1: _fits_now asked the card for kokoro on audio.cpp, so on a
    full card (or no GPU) its first check never ran and English stayed Piper.
    Kokoro on the GPU still needs the room."""
    from integrations.service_tools.vram_manager import vram_manager
    _kokoro_on_audio_cpp(monkeypatch, on_audio_cpp)
    monkeypatch.setattr(vram_manager, 'can_fit', lambda tool_name: False)
    engine = TTSEngine(auto_init=False)
    assert engine._fits_now(BACKEND_KOKORO) is on_audio_cpp


class _LoadedVoice:
    def __init__(self, name, unloaded):
        self.name, self.unloaded = name, unloaded

    def unload_model(self):
        self.unloaded.append(self.name)


@pytest.mark.parametrize('on_audio_cpp', [True, False])
def test_switching_to_a_voice_on_audio_cpp_unloads_and_books_nothing(
        state_path, machine, monkeypatch, on_audio_cpp):
    """rv_4f30 B-F1: a switch to kokoro on audio.cpp unloaded the loaded Tamil
    GPU voice, released its budget and booked kokoro's on a card it never
    uses.  It now leaves them, as a switch to Piper does; kokoro on the GPU
    still makes its room."""
    from tts.tts_engine import BACKEND_INDIC_PARLER
    _kokoro_on_audio_cpp(monkeypatch, on_audio_cpp)
    monkeypatch.setattr(TTSEngine, '_pin_active_tts_backend',
                        lambda self, new_backend, unloaded=(): None)
    engine = TTSEngine(auto_init=False)
    unloaded, booked, released = [], [], []
    engine._backends = {BACKEND_INDIC_PARLER: _LoadedVoice(BACKEND_INDIC_PARLER, unloaded)}
    engine._active_backend = BACKEND_INDIC_PARLER
    engine._vram_manager = types.SimpleNamespace(allocate=booked.append,
                                                 release=released.append)
    engine._switch_backend(BACKEND_KOKORO)
    assert engine._active_backend == BACKEND_KOKORO
    if on_audio_cpp:
        assert (unloaded, booked, released) == ([], [], [])
        assert BACKEND_INDIC_PARLER in engine._backends
    else:
        assert unloaded == [BACKEND_INDIC_PARLER]
        assert released == [engine._get_vram_tool_name(BACKEND_INDIC_PARLER)]
        assert booked == [engine._get_vram_tool_name(BACKEND_KOKORO)]

@pytest.mark.parametrize('on_audio_cpp', [True, False])
def test_an_idle_voice_on_audio_cpp_stays_through_a_switch_to_a_gpu_voice(
        state_path, machine, monkeypatch, on_audio_cpp):
    """rv_daf4 F3: a switch to another GPU voice unloaded an idle kokoro on
    audio.cpp as if it held room this engine booked (it books none), and the
    next English line started its server again.  It now stays, as Piper does;
    the active voice still goes, and kokoro not on audio.cpp goes as before."""
    from tts.tts_engine import BACKEND_CHATTERBOX_TURBO, BACKEND_INDIC_PARLER
    _kokoro_on_audio_cpp(monkeypatch, on_audio_cpp)
    monkeypatch.setattr(TTSEngine, '_pin_active_tts_backend',
                        lambda self, new_backend, unloaded=(): None)
    engine = TTSEngine(auto_init=False)
    unloaded, released = [], []
    engine._backends = {BACKEND_INDIC_PARLER: _LoadedVoice(BACKEND_INDIC_PARLER, unloaded),
                        BACKEND_KOKORO: _LoadedVoice(BACKEND_KOKORO, unloaded)}
    engine._active_backend = BACKEND_INDIC_PARLER
    engine._vram_manager = types.SimpleNamespace(allocate=lambda name: None,
                                                 release=released.append)
    engine._switch_backend(BACKEND_CHATTERBOX_TURBO)
    if on_audio_cpp:
        assert unloaded == [BACKEND_INDIC_PARLER]
        assert BACKEND_KOKORO in engine._backends
    else:
        assert sorted(unloaded) == sorted([BACKEND_INDIC_PARLER, BACKEND_KOKORO])
