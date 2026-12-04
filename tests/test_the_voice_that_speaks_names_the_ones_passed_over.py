"""The line that names the voice that speaks also names every voice passed
over for that language, and why.

Live 3 Dec 2026 20:19 IST, Nunba build #24: Rumi's Tamil reply was spoken by
mms_tts.  The log said only "Fallback succeeded: piper -> mms_tts".  Three
Tamil voices ahead of it on the ladder were passed over without a word:
omnivoice (this app has no backend for it), chatterbox_multilingual (left out
for GPU memory, 0.99 GB free, 14 GB needed) and indic_parler (demoted since
27 Nov).  Those reasons were known (_set_aside_for) but were said only when no
voice at all could speak.

Real TTSEngine._synthesize_with_fallback, _select_backend_for_language,
_fallback_voices, _set_aside_for and the VRAM ladder filter, with the real
VRAM budgets and engine registry.  Stand-ins only at the edges: the catalog's
Tamil ladder, the free GPU memory reading, the worker process, the venv
layer, the runnable check and the handshake record.

    python -m pytest tests/test_the_voice_that_speaks_names_the_ones_passed_over.py -q
"""
import logging
import os
import sys
import threading
import time
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pytest  # noqa: E402

TAMIL = 'வணக்கம், நான் ரூமி.'
OMNIVOICE = 'omnivoice'  # the catalog's first Tamil voice; Nunba has no backend for it
# The catalog's Tamil order (language_priority 0..40, espeak is Piper here).
CATALOG_TA = [OMNIVOICE, 'indic_parler', 'chatterbox_multilingual', 'mms_tts', 'piper']
DEMOTED_AT = time.mktime((2026, 11, 27, 9, 57, 33, 0, 0, -1))
PASSED_OVER = ('; passed over: '
               'chatterbox_multilingual skipped for VRAM (1.0 GB free, 14.0 GB needed); '
               'indic_parler demoted since 2026-11-27 09:57:33 after 1 failure; '
               'omnivoice has no backend in this app')


class _NoCache:
    def get(self, *_a, **_k):
        return None


class _Lines(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.said = []

    def emit(self, record):
        self.said.append(record.getMessage())


@pytest.fixture
def lines():
    log = logging.getLogger('NunbaTTSEngine')
    handler, level = _Lines(), log.level
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    yield handler.said
    log.removeHandler(handler)
    log.setLevel(level)


@pytest.fixture
def engine(monkeypatch, tmp_path):
    """The engine as it stood for Rumi's first Tamil line: Piper selected,
    0.99 GB of GPU free, indic_parler demoted since 27 Nov, mms_tts's
    packages import."""
    from tts import backend_venv, tts_handshake
    from tts import tts_engine as mod
    monkeypatch.setenv('NUNBA_TTS_STATE_PATH', str(tmp_path / 'tts_state.json'))
    collector = types.ModuleType('hartos.exception_collector')
    collector.report_subsystem_failure = lambda **_k: None
    monkeypatch.setitem(sys.modules, 'hartos.exception_collector', collector)
    advice = types.ModuleType('core.error_advice')
    advice.handle_exception = lambda *_a, **_k: None
    monkeypatch.setitem(sys.modules, 'core.error_advice', advice)

    eng = mod.TTSEngine.__new__(mod.TTSEngine)
    eng.auto_init = True
    eng._init_lock = threading.Lock()
    eng._synth_lock = threading.Lock()
    eng._presynth = _NoCache()
    eng._language = 'ta'
    eng._active_backend = mod.BACKEND_PIPER
    eng._hw_detected, eng.has_gpu = True, True
    eng._demoted_backends.add(mod.BACKEND_INDIC_PARLER)
    eng._demotion_meta[mod.BACKEND_INDIC_PARLER] = {'first_demoted_at': DEMOTED_AT}
    eng._consecutive_failures[mod.BACKEND_INDIC_PARLER] = 1

    spoken = []

    class _Worker:
        """The subprocess adapter's place: no worker process starts."""

        def __init__(self, engine_id):
            self.engine_id = engine_id

        def synthesize(self, text, output_path=None, language=None, **_k):
            spoken.append((self.engine_id, language))
            with open(output_path, 'wb') as fh:
                fh.write(b'\0' * 20000)
            return output_path

        def unload_model(self):
            pass

    monkeypatch.setattr(mod, '_SubprocessTTSBackend', _Worker)
    # The catalog's Tamil ladder through the real VRAM filter, at the GPU
    # memory free then.  The filter's cache and skip record are this test's.
    monkeypatch.setattr(mod, '_free_vram_gb', lambda: 0.99)
    monkeypatch.setattr(mod, '_LADDER_FILTER_CACHE', {})
    monkeypatch.setattr(mod, '_VRAM_SKIPS', {})
    monkeypatch.setattr(mod, '_get_lang_preference',
                        lambda lang: mod._filter_ladder_by_vram_budget(list(CATALOG_TA)))
    monkeypatch.setattr(
        mod, '_get_engine_capabilities',
        lambda b=None: (mod._FALLBACK_ENGINE_CAPABILITIES if b is None
                        else mod._FALLBACK_ENGINE_CAPABILITIES.get(b, {})))
    monkeypatch.setattr(backend_venv, 'is_venv_healthy', lambda b, probe_module=None: True)
    monkeypatch.setattr(tts_handshake, 'is_verified_backend', lambda b: True)
    monkeypatch.setattr(tts_handshake, 'is_known_failed', lambda b: False)
    monkeypatch.setattr(mod.TTSEngine, '_import_check_cache',
                        dict(mod.TTSEngine._import_check_cache))
    monkeypatch.setitem(mod.TTSEngine._import_check_cache, '_torch_cuda', True)
    monkeypatch.setitem(mod.TTSEngine._import_check_cache, f'venv:{mod.BACKEND_MMS_TTS}', True)
    pkg = mod.TTSEngine._get_required_package(mod.BACKEND_MMS_TTS)
    if pkg:
        monkeypatch.setitem(mod.TTSEngine._import_check_cache, pkg, True)
    monkeypatch.setattr(mod.TTSEngine, '_vram_allows', lambda self, b: True)
    monkeypatch.setattr(mod.TTSEngine, '_get_vram_tool_name',
                        classmethod(lambda cls, b: None))
    monkeypatch.setattr(mod.TTSEngine, '_try_auto_install_backend',
                        lambda self, b: False)
    return mod, eng, spoken, str(tmp_path / 'line.wav')


def test_the_tamil_fallback_line_names_every_voice_passed_over_and_why(engine, lines):
    mod, eng, spoken, out = engine
    assert eng._synthesize_with_fallback(TAMIL, out, None, 'ta') == out
    assert spoken == [('mms_tts', 'ta')]
    assert eng._active_backend == mod.BACKEND_MMS_TTS
    said = [line for line in lines if line.startswith('Fallback succeeded')]
    assert said == ['Fallback succeeded: piper -> mms_tts' + PASSED_OVER], lines


def test_the_switch_is_said_once_with_its_reasons(engine, lines):
    _mod, eng, _spoken, out = engine
    eng._synthesize_with_fallback(TAMIL, out, None, 'ta')
    assert sum('passed over:' in line for line in lines) == 1, lines


def test_the_selector_names_the_voices_ahead_of_its_pick(engine, lines):
    mod, eng, _spoken, _out = engine
    assert eng._select_backend_for_language('ta') == mod.BACKEND_MMS_TTS
    said = [line for line in lines if line.startswith('Selected backend')]
    assert said == ["Selected backend 'mms_tts' for language 'ta' "
                    "(verified, quality-ordered)" + PASSED_OVER], lines


def test_a_pick_at_the_top_of_the_ladder_passed_nobody_over(engine, lines, monkeypatch):
    """indic_parler is still demoted, but the ladder (after the VRAM filter)
    starts with mms_tts: nothing ahead of the pick was passed over."""
    mod, eng, _spoken, _out = engine
    monkeypatch.setattr(mod, '_get_lang_preference',
                        lambda lang: [mod.BACKEND_MMS_TTS, mod.BACKEND_PIPER])
    assert eng._select_backend_for_language('ta') == mod.BACKEND_MMS_TTS
    said = [line for line in lines if line.startswith('Selected backend')]
    assert said == ["Selected backend 'mms_tts' for language 'ta' "
                    "(verified, quality-ordered)"], lines


def test_no_runnable_voice_says_which_were_passed_over(engine, lines, monkeypatch):
    mod, eng, _spoken, _out = engine
    monkeypatch.setattr(mod.TTSEngine, '_can_run_backend', lambda self, b: False)
    assert eng._select_backend_for_language('ta') == mod.BACKEND_PIPER
    said = [line for line in lines if line.startswith('All backends unavailable')]
    assert len(said) == 1 and said[0].endswith(PASSED_OVER), lines


def test_why_no_voice_is_unchanged(engine):
    """The page's event and the speak route's "No voice available" read
    _set_aside_for: a voice this app has no backend for is never in it, or
    every Indic line's real fault would read as "No voice available"."""
    _mod, eng, _spoken, out = engine
    eng._synthesize_with_fallback(TAMIL, out, None, 'ta')
    assert eng._set_aside_for('ta') == [
        {'backend': 'chatterbox_multilingual', 'why': 'vram',
         'free_gb': 1.0, 'needed_gb': 14.0},
        {'backend': 'indic_parler', 'why': 'demoted', 'failures': 1,
         'since': DEMOTED_AT},
    ]
