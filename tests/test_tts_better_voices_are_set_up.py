"""The voices ranked above the one picked are set up in the background.

RCA 2026-11-30 (installed Nunba, English, RTX 2060, build d370e6ba): every
boot logged "Selected backend 'piper' for language 'en' (verified,
quality-ordered)" and no install of any better voice ever started.  PASS 1 of
_select_backend_for_language picks the best VERIFIED voice and Piper always
counts as verified, so it returned before PASS 2 -- the only place that
started an install of a voice ranked higher.  _set_up_better_voices now walks
those voices, best first, one at a time, until one speaks.

Real: _select_backend_for_language, _set_up_better_voices.  Faked: the import
probe, the installer and the synthesis check (recorded).
"""
import threading
import types

import pytest

from tts import tts_engine as _te

# Read at import, before conftest's autouse fixture turns the walk off for
# every other test (_no_background_voice_setup).
_REAL_WALK = _te.TTSEngine._set_up_better_voices


@pytest.fixture
def ladder(monkeypatch, tmp_path):
    from tts import tts_engine as te
    from tts import tts_handshake as hs
    monkeypatch.setattr(te.TTSEngine, '_set_up_better_voices', _REAL_WALK)
    monkeypatch.setenv('NUNBA_TTS_STATE_PATH', str(tmp_path / 'tts_state.json'))
    monkeypatch.setattr(te.TTSEngine, '_import_check_cache', {'_torch_cuda': True})
    monkeypatch.setattr(te, '_probe_backend_runnable', lambda backend, pkg: False)
    monkeypatch.setattr(te, '_piper_has_voice', lambda lang: True)
    monkeypatch.setattr(te.TTSEngine, '_vram_allows', lambda self, b: True)
    monkeypatch.setattr(te.TTSEngine, '_ensure_hw_detected', lambda self: None)
    monkeypatch.setattr(te.TTSEngine, '_better_voice_walks', set())
    monkeypatch.setattr(te.TTSEngine, '_auto_install_pending', set())
    monkeypatch.setattr(te.TTSEngine, '_BETTER_VOICE_POLL_S', 0.01)
    monkeypatch.setattr(hs, '_cache', {})
    engine = te.TTSEngine(auto_init=False)
    engine.has_gpu = True
    engine._demoted_backends.clear()
    monkeypatch.setattr(te, '_engine', engine)

    def verified(backend, lang='en', ok=True):
        hs._cache[(backend, lang)] = types.SimpleNamespace(ok=ok)

    return types.SimpleNamespace(te=te, hs=hs, engine=engine, verified=verified)


def _join_walk(lang='en'):
    for t in threading.enumerate():
        if t.name == f'tts-better-voices-{lang}':
            t.join(10)
            assert not t.is_alive()


def test_piper_picked_first_still_starts_setting_up_the_voices_above_it(ladder, monkeypatch):
    asked = []
    monkeypatch.setattr(ladder.te.TTSEngine, '_set_up_better_voices',
                        lambda self, better, lang: asked.append((list(better), lang)))
    prefs = [b for b in ladder.te._get_lang_preference('en')
             if ladder.te._is_engine_backend(b)]

    picked = ladder.engine._select_backend_for_language('en')

    assert picked == ladder.te.BACKEND_PIPER
    assert asked == [(prefs[:prefs.index(ladder.te.BACKEND_PIPER)], 'en')]
    assert asked[0][0], 'English ranks voices above Piper'


def test_the_walk_goes_best_first_and_stops_at_the_first_voice_that_speaks(ladder, monkeypatch):
    tried = []
    te = ladder.te

    def fake_install(self, b):
        tried.append(b)
        if b == 'beta':           # installs, then its synthesis passes
            te.TTSEngine._auto_install_pending.add(b)

            def finish():
                ladder.verified(b)
                te.TTSEngine._auto_install_pending.discard(b)
            threading.Timer(0.05, finish).start()
        return False              # 'alpha': its install failed at once

    monkeypatch.setattr(te.TTSEngine, '_try_auto_install_backend', fake_install)

    ladder.engine._set_up_better_voices(['alpha', 'beta', 'gamma'], 'en')
    _join_walk()

    assert tried == ['alpha', 'beta']


def test_an_installed_voice_that_has_not_spoken_gets_one_synthesis(ladder, monkeypatch):
    te = ladder.te
    checked = []
    monkeypatch.setattr(te.TTSEngine, '_try_auto_install_backend', lambda self, b: True)
    monkeypatch.setattr(te.TTSEngine, '_check_and_heal',
                        lambda self, b, progress=None: checked.append(b)
                        or types.SimpleNamespace(ok=(b == 'beta')))

    ladder.engine._set_up_better_voices(['alpha', 'beta', 'gamma'], 'en')
    _join_walk()

    assert checked == ['alpha', 'beta']


def test_demoted_failed_and_already_speaking_voices(ladder, monkeypatch):
    te = ladder.te
    tried = []
    monkeypatch.setattr(te.TTSEngine, '_try_auto_install_backend',
                        lambda self, b: tried.append(b) or False)
    ladder.engine._demoted_backends.add('alpha')
    ladder.verified('beta', ok=False)          # its check is known to fail
    ladder.verified('delta')                   # already speaks: the walk ends

    ladder.engine._set_up_better_voices(['alpha', 'beta', 'gamma', 'delta', 'eps'], 'en')
    _join_walk()

    assert tried == ['gamma']


def test_one_walk_per_language_per_run(ladder, monkeypatch):
    te = ladder.te
    tried = []
    monkeypatch.setattr(te.TTSEngine, '_try_auto_install_backend',
                        lambda self, b: tried.append(b) or False)

    ladder.engine._set_up_better_voices(['alpha'], 'en')
    _join_walk()
    ladder.engine._set_up_better_voices(['alpha'], 'en')
    _join_walk()

    assert tried == ['alpha']


def test_only_the_running_engine_walks(ladder, monkeypatch):
    te = ladder.te
    tried = []
    monkeypatch.setattr(te.TTSEngine, '_try_auto_install_backend',
                        lambda self, b: tried.append(b) or False)
    monkeypatch.setattr(te, '_engine', None)

    ladder.engine._set_up_better_voices(['alpha'], 'en')
    _join_walk()

    assert tried == []
    assert te.TTSEngine._better_voice_walks == set()
