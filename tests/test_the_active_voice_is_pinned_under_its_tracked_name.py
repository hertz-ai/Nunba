"""The active voice is pinned under the name HARTOS's lifecycle manager
tracks it by, so the voice spoken last outlives its worker's idle timer.

WHAT WENT WRONG (live walk, 23 Nov 2026, installed Nunba, local 4B)
  set_language pinned the active voice (J214) as 'tts_mms_tts', its VRAM
  budget name: "J214: pinned active TTS 'tts_mms_tts' (pressure_evict_only=
  True, tracked=False)".  The lifecycle tracks the voice as 'tts-mms-tts'
  (its catalog id), so the pin was a hint nothing read, and the mms_tts
  worker stopped itself after 300 s idle (17:03:27).  A voice the boot
  warm-up started was cold again five minutes later.

THE RULE
  TTSEngine._get_lifecycle_name names the voice by tts_router's one rule
  (_engine_id_to_catalog_id), the name the orchestrator registers it by and
  the worker's idle timer looks its pin up by.  The voice spoken last keeps
  its worker through idle time; a voice is let go when a switch to another
  GPU voice unloads it (TTSEngine._switch_backend).  Piper (no worker) is
  never pinned, and a line in Piper's voice lets no GPU voice go.

WHAT WENT WRONG ON BUILD #40 (desktop walk, 10 Dec 2026)
  The keep was pressure_evict_only, which yields to memory pressure, and the
  8 GB card sat at the 85% line: "evicting 'tts-mms-tts' due to VRAM
  pressure" 15:00:59, then "mms_tts: idle for 300s, stopping worker"
  15:02:57; again after a CPU-pressure eviction (15:19:01 -> 15:30:39).  The
  next Tamil reply waited 15 s.  The keep is now the lifecycle's temporary
  pin (set_pinned, as the face's #220), which no pressure path takes.

WHAT WENT WRONG NEXT (tablet walk, 10 Dec 2026, installed build #39)
  A Tamil reply's English words switched the active voice to Piper, and the
  switch unpinned mms_tts ("J214: unpinned prev TTS 'tts-mms-tts'"
  04:55:54.737): its worker stopped at 05:00:54 ("idle for 300s") and the
  next Tamil line waited 15.3 s for a reload.  Unpinning the voice left
  (not the voice unloaded) also missed Tamil -> English -> Hindi: the switch
  to Hindi unloaded mms_tts while Piper was the voice left.

Real TTSEngine.set_language / _pin_active_tts_backend, the real HARTOS
ModelLifecycleManager, and the real mms_tts ToolWorker object; stand-ins
only for its worker process, the pressure readings and the selector's picks.

    python -m pytest tests/test_the_active_voice_is_pinned_under_its_tracked_name.py -q
"""
import os
import sys
import threading
import time
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pytest  # noqa: E402

IDLE = 300.0


class _Process:
    def __init__(self):
        self.alive = True

    def is_alive(self):
        return self.alive

    def stop(self, timeout=5.0):
        self.alive = False


@pytest.fixture
def node(monkeypatch):
    from integrations.service_tools import mms_tts_tool
    from integrations.service_tools import model_lifecycle as ml

    from tts import tts_engine as mod

    mgr = ml.ModelLifecycleManager()
    mgr._models.clear()
    mgr._persisted_hints.clear()
    pressure = {'vram': False, 'ram': False}
    monkeypatch.setattr(mgr, '_detect_vram_pressure', lambda: pressure['vram'])
    monkeypatch.setattr(mgr, '_detect_ram_pressure', lambda: pressure['ram'])
    monkeypatch.setattr(ml, '_lifecycle_manager', mgr)

    # Build #39's voices: Hindi on DviTTS-Nano, CPU only.  Its VRAM tool name
    # is '', so a switch to it books no GPU room and unloads nothing (rv_jvtts;
    # until 15 Dec the switch asked "not None" and unloaded mms_tts).
    picks = {'en': mod.BACKEND_PIPER, 'ta': mod.BACKEND_MMS_TTS,
             'hi': mod.BACKEND_DVITTS_NANO}
    monkeypatch.setattr(mod.TTSEngine, '_select_backend_for_language',
                        lambda self, language='en': picks[mod._normalize_lang(language)])
    monkeypatch.setattr(mod, '_clear_cuda_cache', lambda: None)
    eng = mod.TTSEngine.__new__(mod.TTSEngine)
    eng._language = 'en'
    eng._active_backend = mod.BACKEND_PIPER
    eng.auto_init = False
    unloaded = []

    class _Voice:
        """A loaded voice; unloading it notes whether it was still pinned."""

        def __init__(self, name):
            self.name = name

        def unload_model(self):
            unloaded.append((self.name, _pinned(mgr)))

    # Piper and Tamil loaded: set_language switches at once, no background
    # load; Hindi is not, so its switch runs _switch_backend.
    eng._backends = {mod.BACKEND_PIPER: _Voice(mod.BACKEND_PIPER),
                     mod.BACKEND_MMS_TTS: _Voice(mod.BACKEND_MMS_TTS)}

    tool = mms_tts_tool._tool
    monkeypatch.setattr(tool, '_worker', _Process())
    monkeypatch.setattr(tool, '_release_vram', lambda: None)

    def idle_past_timeout():
        """The mms_tts worker, alive and idle 301 s, reaches its idle timer."""
        if tool._worker is None:
            tool._worker = _Process()
        monkeypatch.setattr(tool, 'idle_timeout', IDLE)
        tool._last_used = time.monotonic() - (IDLE + 1)
        tool._on_idle()
        if tool._idle_timer is not None:
            tool._idle_timer.cancel()
            tool._idle_timer = None
        return tool._worker is not None

    def set_language(language):
        """set_language, and the background switch it starts, run to its end."""
        eng.set_language(language)
        for t in threading.enumerate():
            if t.name.startswith('tts-switch-'):
                t.join(10)

    return types.SimpleNamespace(mod=mod, mgr=mgr, eng=eng, pressure=pressure,
                                 survives=idle_past_timeout, unloaded=unloaded,
                                 set_language=set_language)


def _pinned(mgr):
    """The lifecycle's temporary pin (set_pinned), on the record or staged."""
    with mgr._lock:
        state = mgr._models.get('tts-mms-tts')
        if state is not None:
            return state.pinned and state.pin_temporary
        return bool(mgr._persisted_hints.get('tts-mms-tts', {}).get('pin_temporary'))


def test_the_voice_is_named_as_the_lifecycle_tracks_it(node):
    mod = node.mod
    assert mod.TTSEngine._get_lifecycle_name(mod.BACKEND_MMS_TTS) == 'tts-mms-tts'
    assert mod.TTSEngine._get_lifecycle_name(mod.BACKEND_PIPER) is None
    node.eng.set_language('ta')
    assert _pinned(node.mgr) is True
    with node.mgr._lock:
        assert 'tts_mms_tts' not in node.mgr._persisted_hints
        assert 'tts_mms_tts' not in node.mgr._models


def test_the_voice_spoken_last_outlives_its_idle_timer(node):
    node.eng.set_language('ta')
    assert node.survives(), 'the active Tamil voice stopped after 301 s idle'


def test_english_words_in_a_tamil_reply_keep_the_tamil_voice_through_idle(node):
    """Walk 10 Dec: Tamil, then the reply's English words in Piper's voice;
    five minutes later the Tamil voice must still be up (it stopped at
    05:00:54)."""
    node.set_language('ta')
    node.set_language('en')
    assert node.eng._active_backend == node.mod.BACKEND_PIPER
    assert _pinned(node.mgr) is True, 'a line in Piper\'s voice unpinned mms_tts'
    assert node.survives(), 'the Tamil voice stopped 301 s after an English line'


def test_tamil_english_hindi_lets_the_tamil_voice_go_when_hindi_unloads_it(node, monkeypatch):
    """The voice let go is the one the switch unloads: after Tamil -> English
    -> Hindi the voice left is Piper, yet the switch to a Hindi voice that
    books GPU room (Indic Parler, on the 'hi' ladder) unloads mms_tts, so
    mms_tts is unpinned then, and not before.  DviTTS-Nano, the fixture's
    Hindi voice, books none and unloads nothing (rv_jvtts F1)."""
    mod = node.mod
    picks = {'en': mod.BACKEND_PIPER, 'ta': mod.BACKEND_MMS_TTS,
             'hi': mod.BACKEND_INDIC_PARLER}
    monkeypatch.setattr(mod.TTSEngine, '_select_backend_for_language',
                        lambda self, language='en': picks[mod._normalize_lang(language)])
    node.set_language('ta')
    node.set_language('en')
    assert _pinned(node.mgr) is True, 'mms_tts let go before anything unloaded it'
    node.set_language('hi')
    # The switch unloads the active voice (Piper) and every GPU voice; mms_tts
    # was still pinned when it was unloaded, and is let go after.
    assert dict(node.unloaded).get(mod.BACKEND_MMS_TTS) is True, node.unloaded
    assert mod.BACKEND_MMS_TTS not in node.eng._backends
    assert _pinned(node.mgr) is False, 'mms_tts unloaded but still pinned'
    assert not node.survives()


@pytest.mark.parametrize('english, kept, on_audio_cpp', [
    ('chatterbox_turbo', False, False),   # another GPU voice: the loading one is let go
    ('piper', True, False),               # Piper: kept, as for a Tamil reply's English words
    ('kokoro', True, True),               # kokoro on audio.cpp: kept, as for Piper (rv_daf4 F1)
], ids=['gpu-voice', 'piper', 'kokoro-on-audio-cpp'])
def test_a_tamil_voice_left_while_it_loads(node, monkeypatch, english, kept, on_audio_cpp):
    """Review of #242 (rv n242 item 4, rv n242b): Tamil, then English before
    the Tamil voice's background load ends.  A pin no pressure ends would hold
    ~1 GB of VRAM until restart, so the loading voice is let go when English
    needs another GPU voice, as _switch_backend lets go a voice it unloads for
    one.  For Piper the load still ends and the voice stays up and kept (a cold
    first Tamil reply's English segment waits 5 s, the load took 15-56 s).
    Back to Tamil after the load, it is pinned again."""
    mod, eng = node.mod, node.eng
    picks = {'en': english, 'ta': mod.BACKEND_MMS_TTS}
    monkeypatch.setattr(mod.TTSEngine, '_select_backend_for_language',
                        lambda self, language='en': picks[mod._normalize_lang(language)])
    monkeypatch.setattr(mod, '_speaks_through_audio_cpp',
                        lambda backend: on_audio_cpp and backend == english)
    # _switch_backend's own test, the engine's one rule (rv_9796 F1).
    assert (not eng._books_gpu_room(english)) is kept
    del eng._backends[mod.BACKEND_MMS_TTS]   # not loaded: set_language loads it in the background
    loading = threading.Event()
    real_switch = eng._switch_backend

    def slow_switch(backend):
        loading.wait(10)
        real_switch(backend)

    monkeypatch.setattr(eng, '_switch_backend', slow_switch)
    eng.set_language('ta')
    assert _pinned(node.mgr) is True
    eng.set_language('en')                    # the Tamil load has not ended
    loading.set()
    for t in threading.enumerate():
        if t.name.startswith('tts-switch-'):
            t.join(10)
    assert _pinned(node.mgr) is kept, (
        'the Tamil voice left while loading for a GPU voice is still pinned' if not kept
        else 'an English line in Piper during the Tamil load let the Tamil voice go')
    assert node.survives() is kept
    node.set_language('ta')
    assert _pinned(node.mgr) is True, 'back to Tamil, its loaded voice is not pinned'


@pytest.mark.parametrize('pressure', ['vram', 'ram'])
def test_the_active_voice_outlives_its_idle_timer_on_a_full_card(node, pressure):
    """Build #40 walk: the card sat at the 85% line, so a keep that yielded to
    pressure let the worker's timer stop mms_tts 300 s after its load."""
    node.eng.set_language('ta')
    node.pressure[pressure] = True
    assert node.survives(), f'the active Tamil voice stopped under {pressure} pressure'


def test_no_pressure_phase_takes_the_active_voice(node, monkeypatch):
    """Build #40 walk: 'evicting tts-mms-tts due to VRAM pressure' 15:00:59
    and '... due to CPU pressure' 15:19:01, then its worker stopped."""
    mgr = node.mgr
    node.eng.set_language('ta')
    mgr._on_tool_started('tts-mms-tts', device='gpu', inprocess=False, model_type='tts')
    with mgr._lock:
        mgr._models['tts-mms-tts'].last_access_time = time.time() - 2 * IDLE
    mgr._update_priorities()
    taken = []
    monkeypatch.setattr(mgr, '_do_unload', taken.append)
    monkeypatch.setattr(mgr, '_do_offload_to_cpu', taken.append)
    node.pressure['vram'] = True
    mgr._respond_to_vram_pressure()
    mgr._respond_to_cpu_pressure()
    mgr._evict_idle_models()
    assert taken == [], taken
    assert node.survives()
