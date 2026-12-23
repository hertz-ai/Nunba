"""A voice engine that also runs on the CPU is never refused for lack of free
GPU memory: it keeps its place in a language's ladder, the selector can pick
it, and it speaks the line.  A GPU-only engine keeps every VRAM check.

Live 14 Nov 2026 19:39 IST, build 75, the owner's desktop: the local LLMs held
all but 1021 MiB of the 8 GB GPU, and a Tamil reply got no audio at all:

    Active backend 'piper' cannot speak lang='ta'; routing through
    capability-gated fallback chain ...
    TTS unavailable for lang=ta: no capable backend fits on this hardware.
    Tried ['omnivoice', 'piper'], capable set ['chatterbox_multilingual',
    'indic_parler', 'mms_tts', ...]

The ladder filter dropped mms_tts (VRAM budget 1.0 GB minimum) and Indic
Parler (2.0 GB), the selector had refused mms_tts for the same reason and
picked Piper, and the speak path hands a line to Piper whenever the GPU has no
room, which for Tamil is no audio.  The HARTOS engine registry says mms_tts
runs on the CPU (device GPU_PREFERRED, "CPU works, GPU faster"); the day
before, the same agent spoke Tamil through mms_tts in 7 s.

Real TTSEngine.synthesize, _synth_speech_segment, _speak_with_active_engine,
_synthesize_with_fallback, _select_backend_for_language, _can_run_backend,
_vram_allows, _switch_backend, initialize, _create_backend, and the real
_get_lang_preference with its VRAM filter.  The device class comes from the
real HARTOS ENGINE_REGISTRY (the single source of truth).  Stand-ins only at
the edges: the worker adapter and Piper (no process, no model), the VRAM
manager (free memory as nvidia-smi showed it, the decisions HARTOS's
VRAMManager makes from it), the package probe, the handshake record, the venv
layer, the lifecycle manager, the auto-installer, the realtime publisher and
the self-heal reporters.  The catalog is not loaded; the ladders below are the
order it gave live (HARTOS LANG_ENGINE_PREFERENCE in Nunba backend names).

    python -m pytest tests/test_tts_cpu_capable_engine_speaks_without_vram.py -q
"""
import os
import sys
import threading
import types
import wave
from unittest.mock import MagicMock

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pytest  # noqa: E402

TA = 'அர்ஜுன், இங்கே பாரு!'
EN = 'Look at this robot.'
OMNIVOICE = 'omnivoice'  # a catalog engine with no Nunba backend constant
LIVE_FREE_GB = 1021 / 1024   # nvidia-smi, 14 Nov 19:39 IST
NO_ROOM_GB = 0.3             # below every engine's load and inference need

# VRAM_BUDGETS (min_vram_gb, model_gb) as HARTOS vram_manager declares them.
BUDGETS = {
    'tts_mms_tts': (1.0, 0.7),
    'tts_indic_parler': (2.0, 1.8),
    'tts_chatterbox_ml': (14.0, 12.0),
    'tts_chatterbox_turbo': (5.6, 4.5),
    'tts_xtts_v2': (2.5, 2.0),
    'tts_melotts': (1.5, 1.0),
    'tts_kokoro': (0.5, 0.2),
    'tts_cosyvoice3': (4.0, 3.5),
}


class _NoCache:
    def get(self, *_a, **_k):
        return None


def _write_wav(path):
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b'\0\0' * 8000)
    return path


class _Vram:
    """Free memory as nvidia-smi showed it; can_fit and suggest_offload_mode
    decide from it as HARTOS VRAMManager does (full residency needs
    min_vram; 'gpu' needs the model size, 'cpu_offload' half of it)."""

    def __init__(self, log):
        self.free = LIVE_FREE_GB
        self.log = log

    def get_free_vram(self):
        return self.free

    def can_fit(self, tool):
        budget = BUDGETS.get(tool)
        return budget is None or self.free >= budget[0]

    def suggest_offload_mode(self, tool):
        budget = BUDGETS.get(tool)
        if budget is None or self.free >= budget[1]:
            return 'gpu'
        return 'cpu_offload' if self.free >= budget[1] * 0.5 else 'cpu_only'

    def allocate(self, tool):
        self.log.allocated.append(tool)
        return self.can_fit(tool)

    def release(self, tool):
        self.log.released.append(tool)


@pytest.fixture
def rig(monkeypatch, tmp_path):
    # The registry is HARTOS's own: the device class is read from it.
    from integrations.channels.media.tts_router import ENGINE_REGISTRY, TTSDevice

    import tts as tts_pkg
    from tts import backend_venv
    from tts import tts_engine as mod
    assert ENGINE_REGISTRY['mms_tts'].device == TTSDevice.GPU_PREFERRED
    assert ENGINE_REGISTRY['indic_parler'].device == TTSDevice.GPU_ONLY
    assert ENGINE_REGISTRY['chatterbox_ml'].device == TTSDevice.GPU_ONLY

    monkeypatch.setenv('NUNBA_TTS_STATE_PATH', str(tmp_path / 'tts_state.json'))
    collector = types.ModuleType('hartos.exception_collector')
    collector.report_subsystem_failure = lambda **_k: None
    monkeypatch.setitem(sys.modules, 'hartos.exception_collector', collector)
    advice = types.ModuleType('core.error_advice')
    advice.handle_exception = lambda *_a, **_k: None
    monkeypatch.setitem(sys.modules, 'core.error_advice', advice)
    lifecycle = types.ModuleType('integrations.service_tools.model_lifecycle')
    mlm = MagicMock()
    mlm.request_swap.return_value = None  # nothing idle to evict: the LLMs hold it
    lifecycle.get_model_lifecycle_manager = lambda: mlm
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.model_lifecycle', lifecycle)
    realtime = types.ModuleType('core.realtime')
    realtime.publish_async = lambda *_a, **_k: None
    monkeypatch.setitem(sys.modules, 'core.realtime', realtime)

    log = types.SimpleNamespace(spoken=[], built=[], unloaded=[], allocated=[],
                                released=[], installs=[])
    vram = _Vram(log)
    vram_mod = types.ModuleType('integrations.service_tools.vram_manager')
    vram_mod.VRAM_BUDGETS = BUDGETS
    vram_mod.vram_manager = vram
    vram_mod.get_vram_manager = lambda: vram
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.vram_manager', vram_mod)
    monkeypatch.setattr(mod, '_LADDER_FILTER_CACHE', {})
    monkeypatch.setattr(mod, '_clear_cuda_cache', lambda: None)
    # Each voice's venv as this test lays it out (no torch unless a test
    # writes one): the order rule reads a GPU voice's torch build from it
    # (_gpu_voice_on_cpu_torch), never this machine's own venvs.
    import core.venv_paths as venv_paths
    venvs = tmp_path / 'venvs'
    monkeypatch.setattr(venv_paths, 'venv_site_packages',
                        lambda backend: str(venvs / backend / 'Lib' / 'site-packages'))

    # The catalog is not loaded; these are the ladders it gave live.
    monkeypatch.setitem(sys.modules, 'models.catalog', None)
    monkeypatch.setitem(mod._FALLBACK_LANG_ENGINE_PREFERENCE, 'ta', [
        OMNIVOICE, mod.BACKEND_INDIC_PARLER, mod.BACKEND_CHATTERBOX_ML,
        mod.BACKEND_MMS_TTS, mod.BACKEND_PIPER])
    monkeypatch.setitem(mod._FALLBACK_LANG_ENGINE_PREFERENCE, 'en', [
        mod.BACKEND_CHATTERBOX_TURBO, OMNIVOICE, mod.BACKEND_NEUTTS_AIR,
        mod.BACKEND_MELOTTS, mod.BACKEND_XTTS_V2, mod.BACKEND_F5,
        mod.BACKEND_KOKORO, mod.BACKEND_PIPER, mod.BACKEND_COSYVOICE3,
        mod.BACKEND_MMS_TTS])

    # What this desktop has installed and handshake-verified.
    installed = {mod.BACKEND_MMS_TTS, mod.BACKEND_INDIC_PARLER, mod.BACKEND_CHATTERBOX_ML}
    monkeypatch.setattr(mod, '_probe_backend_runnable', lambda b, _pkg: b in installed)
    monkeypatch.setattr(mod.TTSEngine, '_import_check_cache', {'_torch_cuda': True})
    handshake = types.ModuleType('tts.tts_handshake')
    handshake.is_verified_backend = lambda b: b in installed
    handshake.is_known_failed = lambda b: False
    monkeypatch.setitem(sys.modules, 'tts.tts_handshake', handshake)
    monkeypatch.setattr(tts_pkg, 'tts_handshake', handshake, raising=False)
    monkeypatch.setattr(backend_venv, 'is_venv_healthy', lambda b, probe_module=None: True)
    monkeypatch.setattr(mod.TTSEngine, '_try_auto_install_backend',
                        lambda self, b: log.installs.append(b) or False)

    class _Voice:
        """A worker adapter's or Piper's place: no process, no model."""

        def __init__(self, engine_id):
            log.built.append(engine_id)
            self.engine_id = engine_id
            self._device = None  # its worker has not started

        def synthesize(self, text, output_path=None, language=None, **_k):
            if self.engine_id == mod.BACKEND_PIPER and mod._normalize_lang(language) != 'en':
                raise RuntimeError(f'piper: no voice for {language}')
            log.spoken.append((self.engine_id, text, language))
            return _write_wav(output_path)

        def unload_model(self):
            log.unloaded.append(self.engine_id)

    monkeypatch.setattr(mod, '_SubprocessTTSBackend', _Voice)
    monkeypatch.setattr(mod, '_LazyPiper', lambda: _Voice(mod.BACKEND_PIPER))

    eng = mod.TTSEngine.__new__(mod.TTSEngine)
    eng.auto_init = True
    eng._init_lock = threading.Lock()
    eng._synth_lock = threading.Lock()
    eng._presynth = _NoCache()
    eng._initialized = True
    eng._hw_detected = True
    eng.has_gpu = True
    eng._vram_manager = vram

    def start(active, language, loaded=None, on_cuda=False):
        eng._active_backend = active
        eng._language = language
        names = [active] if loaded is None else loaded
        eng._backends = {n: _Voice(n) for n in names}
        for inst in eng._backends.values():
            inst._device = 'cuda' if on_cuda else None
        log.built.clear()
        return eng

    return types.SimpleNamespace(mod=mod, start=start, log=log, vram=vram,
                                 out=str(tmp_path / 'line.wav'), venvs=venvs)


def _speak(rig, eng, entry, text, lang):
    """A whole line through synthesize(), or one speech segment."""
    if entry == 'line':
        return eng.synthesize(text, output_path=rig.out, language=lang)
    return eng._synth_speech_segment(text, lang, rig.out)


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_tamil_line_reaches_mms_tts_when_the_gpu_is_busy(rig, entry):
    """The live replay: Piper selected, 1021 MiB free.  The Tamil line is
    spoken by mms_tts, not refused with 'no capable backend fits'."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'ta')
    assert _speak(rig, eng, entry, TA, 'ta') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_MMS_TTS, TA, 'ta')]
    assert rig.log.built == [mod.BACKEND_MMS_TTS]


def test_the_selector_picks_mms_tts_for_tamil_when_the_gpu_is_busy(rig):
    """At 1021 MiB free the selector picks mms_tts for Tamil (it picked Piper,
    which has no Tamil voice), and Indic Parler, GPU-only and 2 GB, stays out."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    assert eng._select_backend_for_language('ta') == mod.BACKEND_MMS_TTS


def test_the_tamil_ladder_keeps_mms_tts_and_drops_the_gpu_only_engines(rig):
    mod = rig.mod
    ladder = mod._get_lang_preference('ta')
    assert mod.BACKEND_MMS_TTS in ladder
    assert mod.BACKEND_INDIC_PARLER not in ladder
    assert mod.BACKEND_CHATTERBOX_ML not in ladder


def test_with_room_on_the_gpu_the_tamil_ladder_is_whole(rig):
    mod = rig.mod
    rig.vram.free = 16.0
    assert mod._get_lang_preference('ta') == [
        OMNIVOICE, mod.BACKEND_INDIC_PARLER, mod.BACKEND_CHATTERBOX_ML,
        mod.BACKEND_MMS_TTS, mod.BACKEND_PIPER]


@pytest.mark.parametrize('entry', ['line', 'segment'])
@pytest.mark.parametrize('on_cuda', [False, True], ids=['not-started', 'running'])
def test_mms_tts_without_gpu_room_speaks_the_tamil_line_itself(rig, entry, on_cuda):
    """mms_tts is selected and the GPU has no room to load it or to run it:
    it speaks the line itself, uncounted, and stays selected.  Before,
    the line went to Piper only, and for Tamil that was no audio."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_MMS_TTS, 'ta', on_cuda=on_cuda)
    rig.vram.free = NO_ROOM_GB
    assert _speak(rig, eng, entry, TA, 'ta') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_MMS_TTS, TA, 'ta')]
    assert eng._active_backend == mod.BACKEND_MMS_TTS
    assert not eng._consecutive_failures.get(mod.BACKEND_MMS_TTS)


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_gpu_only_engine_without_room_still_hands_this_line_to_piper(rig, entry):
    """Indic Parler is GPU-only: with no room, Piper speaks this English line;
    Indic Parler is not asked, not counted, and stays selected."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_INDIC_PARLER, 'en')
    rig.vram.free = NO_ROOM_GB
    assert _speak(rig, eng, entry, EN, 'en') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_PIPER, EN, 'en')]
    assert eng._active_backend == mod.BACKEND_INDIC_PARLER
    assert not eng._consecutive_failures.get(mod.BACKEND_INDIC_PARLER)


def test_a_gpu_only_engine_that_does_not_fit_is_not_selected(rig):
    """Only Indic Parler and Chatterbox ML (both GPU-only) in the ladder: the
    selector refuses both at 1021 MiB free and falls back to Piper."""
    mod = rig.mod
    rig.mod._FALLBACK_LANG_ENGINE_PREFERENCE['ta'] = [
        mod.BACKEND_INDIC_PARLER, mod.BACKEND_CHATTERBOX_ML, mod.BACKEND_PIPER]
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    assert not eng._vram_allows(mod.BACKEND_INDIC_PARLER)
    assert eng._select_backend_for_language('ta') == mod.BACKEND_PIPER


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_an_english_line_still_goes_to_piper(rig, entry):
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    assert eng._select_backend_for_language('en') == mod.BACKEND_PIPER
    assert _speak(rig, eng, entry, EN, 'en') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_PIPER, EN, 'en')]


def test_switching_to_mms_tts_still_unloads_the_other_gpu_engines(rig):
    """The rule of 3ebaee4f holds: a switch to an engine with a VRAM budget
    unloads the active engine and every other loaded engine with one."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en',
                    loaded=[mod.BACKEND_PIPER, mod.BACKEND_INDIC_PARLER])
    eng._switch_backend(mod.BACKEND_MMS_TTS)
    assert sorted(rig.log.unloaded) == sorted([mod.BACKEND_PIPER, mod.BACKEND_INDIC_PARLER])
    assert rig.log.released == ['tts_indic_parler']
    assert eng._active_backend == mod.BACKEND_MMS_TTS
    assert set(eng._backends) == {mod.BACKEND_MMS_TTS}


# Review of f885318e (rv_66e6x, must-fix): engines the registry says run on
# the CPU kept their place in the English ladder, so with kokoro and melotts
# installed and the GPU full the selector picked melotts on the CPU over
# kokoro on the GPU (1021 MiB free) and over Piper (0.3 GB), and a running
# kokoro with no headroom kept an English line on the full GPU.  A full GPU
# now decides the order (those engines go last) and the speak path keeps
# Piper for a language Piper speaks.

def _english_engines_installed(rig, monkeypatch):
    mod = rig.mod
    have = {mod.BACKEND_MMS_TTS, mod.BACKEND_INDIC_PARLER, mod.BACKEND_CHATTERBOX_ML,
            mod.BACKEND_MELOTTS, mod.BACKEND_KOKORO}
    monkeypatch.setattr(mod, '_probe_backend_runnable', lambda b, _pkg: b in have)
    monkeypatch.setattr(sys.modules['tts.tts_handshake'], 'is_verified_backend',
                        lambda b: b in have)
    monkeypatch.setattr(mod.TTSEngine, '_import_check_cache', {'_torch_cuda': True})


@pytest.mark.parametrize('free, expected', [(LIVE_FREE_GB, 'kokoro'), (NO_ROOM_GB, 'piper')],
                         ids=['1021MiB', '0.3GB'])
def test_on_a_full_gpu_english_keeps_the_pick_it_had(rig, monkeypatch, free, expected):
    """kokoro (0.5 GB) fits in 1021 MiB and is picked as before; at 0.3 GB
    Piper is.  melotts (1.5 GB) would run on the CPU, so it goes after them."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    rig.vram.free = free
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    want = {'kokoro': mod.BACKEND_KOKORO, 'piper': mod.BACKEND_PIPER}[expected]
    assert eng._select_backend_for_language('en') == want
    ladder = mod._get_lang_preference('en')
    assert ladder.index(mod.BACKEND_MELOTTS) > ladder.index(want), ladder


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_running_kokoro_without_headroom_hands_an_english_line_to_piper(rig, entry):
    """kokoro's worker is on the GPU and 0.3 GB is free: Piper speaks this
    English line, kokoro stays selected and is not counted (as before
    f885318e).  Only a language Piper cannot speak stays with the engine."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_KOKORO, 'en', on_cuda=True)
    rig.vram.free = NO_ROOM_GB
    assert _speak(rig, eng, entry, EN, 'en') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_PIPER, EN, 'en')]
    assert eng._active_backend == mod.BACKEND_KOKORO
    assert not eng._consecutive_failures.get(mod.BACKEND_KOKORO)


# Owner 2026-12-06: "the task of talking realtime for a realtime capability take
# more priority than ladder won engine working via CPU ... all following existing
# framework not a new design".  Live that day English spoke on kokoro, whose venv
# held torch 2.14.1+cpu: 13 lines, mean 9.9 s, 12 over the 3 s budget; piper's
# English first sentence takes 0.59 s.  kokoro's 0.5 GB budget fits, so the order
# rule above counted it as fitting as it is, though it ran on the CPU anyway.

def _torch_build(rig, backend, version):
    """The torch a voice's venv holds, as pip writes torch/version.py."""
    torch_dir = rig.venvs / backend / 'Lib' / 'site-packages' / 'torch'
    torch_dir.mkdir(parents=True, exist_ok=True)
    (torch_dir / 'version.py').write_text(
        f"from typing import Optional\n\n__version__ = '{version}'\n", encoding='utf-8')


@pytest.mark.parametrize('torch_build, expected', [('2.14.1+cpu', 'piper'),
                                                   ('2.14.1+cu124', 'kokoro')],
                         ids=['cpu-torch', 'gpu-torch'])
def test_a_gpu_voice_on_cpu_torch_goes_after_the_voices_that_run_as_they_are(
        rig, monkeypatch, torch_build, expected):
    """1021 MiB free, kokoro's 0.5 GB fits: with the CPU torch build in its venv
    kokoro runs on the CPU whatever the room, so it goes after Piper and English
    picks Piper; with the GPU build it keeps the pick it had."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _torch_build(rig, mod.BACKEND_KOKORO, torch_build)
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    want = {'kokoro': mod.BACKEND_KOKORO, 'piper': mod.BACKEND_PIPER}[expected]
    assert eng._select_backend_for_language('en') == want
    ladder = mod._get_lang_preference('en')
    if expected == 'piper':
        assert ladder.index(mod.BACKEND_KOKORO) > ladder.index(mod.BACKEND_PIPER), ladder


def test_a_voice_given_gpu_torch_gets_its_place_back_with_no_cache_cleared(rig, monkeypatch):
    """The swap that gives kokoro its GPU build (backend_venv._swap_in_gpu_torch)
    changes the order on the next read: the ladder's cache knows the build."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _torch_build(rig, mod.BACKEND_KOKORO, '2.14.1+cpu')
    before = mod._get_lang_preference('en')
    assert before.index(mod.BACKEND_KOKORO) > before.index(mod.BACKEND_PIPER), before
    _torch_build(rig, mod.BACKEND_KOKORO, '2.14.1+cu124')
    after = mod._get_lang_preference('en')
    assert after.index(mod.BACKEND_KOKORO) < after.index(mod.BACKEND_PIPER), after


def test_a_cpu_only_voice_with_cpu_torch_is_not_counted_as_a_gpu_voice_on_cpu(rig, monkeypatch):
    """CPU torch is a CPU_ONLY voice's own build (the registry's device), so the
    check the order rule reads does not count it: only GPU voices are moved."""
    mod = rig.mod
    registry = mod._get_engine_registry()
    from integrations.channels.media.tts_router import TTSDevice
    cpu_only = [be for be, key in mod._BACKEND_TO_REGISTRY_KEY.items()
                if registry.get(key) is not None and registry[key].device == TTSDevice.CPU_ONLY]
    assert cpu_only, 'no CPU_ONLY voice in the registry map to check'
    for be in cpu_only:
        _torch_build(rig, be, '2.14.1+cpu')
        assert not mod._gpu_voice_on_cpu_torch(be), be


# Owner 2026-12-11: "let's quickly wire it similar to how llama.cpp is
# autosetup".  Kokoro speaking through audio.cpp's server (tts/audio_cpp.py)
# runs on the CPU but not on torch, so the CPU-torch rule above does not move
# it; what setup measured of it decides, at a 60-char first sentence
# (_FIRST_SENTENCE_CHARS): ahead of Piper while making it keeps up with
# playing it, after Piper when not.  The rows below are speech_cost rows as
# record_speech_cost keeps them; the 'keeps up' one is the line fitted to
# audio.cpp's Kokoro on the owner's desktop on 2026-12-11 (61 chars 3.95 s for
# 4.0 s of audio, 123 chars 7.91 s); the 'falls behind' one is the same with
# 0.5 s a call, which puts the 60-char sentence past its playing time.

KEEPS_UP = {'per_call_s': 0.05, 'per_char_s': 0.064, 'audio_per_char_s': 0.0656, 'at': 0}
FALLS_BEHIND = {'per_call_s': 0.5, 'per_char_s': 0.064, 'audio_per_char_s': 0.0656, 'at': 0}


def _through_audio_cpp(rig, monkeypatch, *backends, build=None, on_disk=None):
    """audio.cpp's server, GGUF and eSpeak set up for ``backends`` only;
    ``build``: the AUDIOCPP_BACKEND its install record names.  ``on_disk``: a
    folder the server and the GGUF are written into and named from by their
    full paths, so audio_cpp.installed_stamp can stamp them."""
    from integrations.service_tools import kokoro_tool

    from tts import audio_cpp
    names = {'AUDIOCPP_SERVER': 'audiocpp_server.exe'}
    if on_disk is not None:
        srv, gguf = on_disk / 'audiocpp_server.exe', on_disk / 'kokoro.gguf'
        srv.write_bytes(b'x')
        gguf.write_bytes(b'x')
        names = {'AUDIOCPP_SERVER': str(srv), 'AUDIOCPP_MODEL': str(gguf)}
    if build:
        names['AUDIOCPP_BACKEND'] = build
    monkeypatch.setattr(audio_cpp, 'runtime',
                        lambda b: dict(names) if b in backends else None)
    # Its worker's environment, as audio_cpp.wire_worker names it: HARTOS
    # places the worker by it (kokoro_tool.kokoro_placement).
    monkeypatch.setattr(kokoro_tool._tool, 'env',
                        dict(names) if rig.mod.BACKEND_KOKORO in backends else {})


def _measured(rig, monkeypatch, eng, backend, row):
    monkeypatch.setattr(rig.mod, '_engine', eng)
    eng._speech_cost = {backend: {'en': {'cpu': dict(row)}}} if row else {}


@pytest.mark.parametrize('row, expected', [(None, 'kokoro'), (KEEPS_UP, 'kokoro'),
                                           (FALLS_BEHIND, 'piper')],
                         ids=['unmeasured', 'keeps-up', 'falls-behind'])
def test_kokoro_through_audio_cpp_is_placed_by_its_measured_speed(rig, monkeypatch, row, expected):
    """Its venv still holds the CPU torch build (its Python fallback): through
    audio.cpp the CPU-torch rule does not put it after Piper; its measured
    speed does, when its first sentence takes longer to make than to play."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _torch_build(rig, mod.BACKEND_KOKORO, '2.14.1+cpu')
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO)
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, row)
    want = {'kokoro': mod.BACKEND_KOKORO, 'piper': mod.BACKEND_PIPER}[expected]
    assert eng._select_backend_for_language('en') == want
    ladder = mod._get_lang_preference('en')
    ahead = ladder.index(mod.BACKEND_KOKORO) < ladder.index(mod.BACKEND_PIPER)
    assert ahead == (expected == 'kokoro'), ladder
    assert not mod._gpu_voice_on_cpu_torch(mod.BACKEND_KOKORO)


def test_kokoro_through_audio_cpp_keeps_its_place_on_a_full_gpu(rig, monkeypatch):
    """0.3 GB free puts kokoro after Piper when it would need the GPU
    (test_on_a_full_gpu_english_keeps_the_pick_it_had); through audio.cpp it
    needs none, so the room on the GPU does not move it."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO)
    rig.vram.free = NO_ROOM_GB
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, KEEPS_UP)
    ladder = mod._get_lang_preference('en')
    assert ladder.index(mod.BACKEND_KOKORO) < ladder.index(mod.BACKEND_PIPER), ladder


def test_a_new_measure_reorders_the_ladder_with_no_cache_cleared(rig, monkeypatch):
    """The ladder's cache knows which audio.cpp voices fall behind, so the
    measure a check records moves the voice on the next read."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO)
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, FALLS_BEHIND)
    before = mod._get_lang_preference('en')
    assert before.index(mod.BACKEND_KOKORO) > before.index(mod.BACKEND_PIPER), before
    eng._speech_cost[mod.BACKEND_KOKORO]['en']['cpu'] = dict(KEEPS_UP)
    after = mod._get_lang_preference('en')
    assert after.index(mod.BACKEND_KOKORO) < after.index(mod.BACKEND_PIPER), after


@pytest.mark.parametrize('build, free, expected', [('cuda', 4.0, 'kokoro'),
                                                   ('cuda', NO_ROOM_GB, 'piper'),
                                                   ('cpu', 4.0, 'piper')],
                         ids=['gpu-build-with-room', 'gpu-build-no-room', 'cpu-build'])
def test_a_voice_on_a_gpu_build_with_room_goes_ahead_of_piper_whatever_its_cpu_speed(
        rig, monkeypatch, build, free, expected):
    """rv_2848 F4: after the upgrade the CPU row that fell behind still put
    kokoro after Piper, so the GPU build was fetched and English kept Piper.
    With room HARTOS starts it on the GPU; without room it runs on the CPU,
    where its CPU speed still decides."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO, build=build)
    rig.vram.free = free
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, FALLS_BEHIND)
    ladder = mod._get_lang_preference('en')
    ahead = ladder.index(mod.BACKEND_KOKORO) < ladder.index(mod.BACKEND_PIPER)
    assert ahead == (expected == 'kokoro'), ladder


def test_an_upgrade_reorders_the_ladder_with_no_cache_cleared(rig, monkeypatch):
    """The GPU build is in the ladder's cache key, so the swap the upgrade
    makes moves the voice on the next read."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO, build='cpu')
    rig.vram.free = 4.0
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, FALLS_BEHIND)
    before = mod._get_lang_preference('en')
    assert before.index(mod.BACKEND_KOKORO) > before.index(mod.BACKEND_PIPER), before
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO, build='cuda')
    after = mod._get_lang_preference('en')
    assert after.index(mod.BACKEND_KOKORO) < after.index(mod.BACKEND_PIPER), after


@pytest.mark.parametrize('fits, free, expected', [(False, 4.0, 'piper'), (True, 0.3, 'kokoro')],
                         ids=['room-held-for-a-starting-chat-model', 'its-own-booking-counted'])
def test_the_order_asks_the_room_test_hartos_places_it_by(rig, monkeypatch, fits, free, expected):
    """rv_471c A: the order read free VRAM while HARTOS places a GPU build by
    vram_manager.can_fit, which also counts the room held for a chat model
    that is starting and the voice's own booking.  Measured: at 2.5 GB free
    with 4.3 GB held kokoro was ordered first and started on the CPU (#233
    again); holding its own booking at 0.56 GB free it was ordered after
    Piper."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO, build='cuda')
    rig.vram.free = free
    monkeypatch.setattr(rig.vram, 'can_fit', lambda tool: fits if tool == 'tts_kokoro' else True)
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, FALLS_BEHIND)
    ladder = mod._get_lang_preference('en')
    ahead = ladder.index(mod.BACKEND_KOKORO) < ladder.index(mod.BACKEND_PIPER)
    assert ahead == (expected == 'kokoro'), ladder


@pytest.mark.parametrize('alive, run_mode, expected', [(True, 'cpu', 'piper'),
                                                       (True, 'gpu', 'kokoro'),
                                                       (False, 'cpu', 'kokoro')],
                         ids=['running-on-the-cpu', 'running-on-the-gpu', 'not-running'])
def test_a_running_worker_keeps_its_place_whatever_the_room_now(rig, monkeypatch, alive,
                                                                run_mode, expected):
    """rv_bea1 A2: HARTOS places the worker when it starts and keeps it there,
    so a Kokoro already speaking on the CPU (placed on a full card, or fallen
    back from a failed GPU start) stays behind playback when the card frees
    up; ordered first, it was #233 for the rest of the session.  The worker is
    HARTOS's own (kokoro_tool._tool), asked through its placement rule."""
    from integrations.service_tools import kokoro_tool
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO, build='cuda')
    rig.vram.free = 4.0
    monkeypatch.setattr(kokoro_tool._tool, 'run_mode', run_mode)
    monkeypatch.setattr(kokoro_tool._tool, 'is_alive', lambda: alive)
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, FALLS_BEHIND)
    ladder = mod._get_lang_preference('en')
    ahead = ladder.index(mod.BACKEND_KOKORO) < ladder.index(mod.BACKEND_PIPER)
    assert ahead == (expected == 'kokoro'), ladder


# ── The order asks HARTOS where a voice runs (conf_1215 F-PLACE) ─────────
# The registry spec names the function (tool_placement on its tool_module);
# the order carries no engine name and no copy of the rule.

def _spec_with(monkeypatch, engine, **fields):
    import dataclasses

    from integrations.channels.media.tts_router import ENGINE_REGISTRY
    monkeypatch.setitem(ENGINE_REGISTRY, engine,
                        dataclasses.replace(ENGINE_REGISTRY[engine], **fields))


@pytest.mark.parametrize('place, expected', [('gpu', 'kokoro'), ('cpu', 'piper'), (None, 'piper')])
def test_the_order_takes_the_placement_the_voices_spec_names(rig, monkeypatch, place, expected):
    from integrations.service_tools import kokoro_tool
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO, build='cuda')
    rig.vram.free = 4.0
    monkeypatch.setattr(kokoro_tool, 'kokoro_placement', lambda: place)
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, FALLS_BEHIND)
    ladder = mod._get_lang_preference('en')
    ahead = ladder.index(mod.BACKEND_KOKORO) < ladder.index(mod.BACKEND_PIPER)
    assert ahead == (expected == 'kokoro'), ladder


def test_a_voice_whose_spec_names_no_placement_has_no_gpu_room(rig, monkeypatch):
    """A GPU build with room, but the spec names no placement: the order does
    not derive one, so its CPU speed places it (after Piper)."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO, build='cuda')
    _spec_with(monkeypatch, 'kokoro', tool_placement=None)
    rig.vram.free = 4.0
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_KOKORO, FALLS_BEHIND)
    ladder = mod._get_lang_preference('en')
    assert ladder.index(mod.BACKEND_KOKORO) > ladder.index(mod.BACKEND_PIPER), ladder


def test_any_voice_on_audio_cpp_is_placed_by_its_own_spec(rig, monkeypatch):
    """The order names no engine: melotts set up on audio.cpp, whose spec
    names a placement that answers 'gpu', goes ahead of Piper whatever its
    CPU speed, as Kokoro does."""
    mod = rig.mod
    where = types.ModuleType('placement_under_test')
    where.place = lambda: 'gpu'
    monkeypatch.setitem(sys.modules, 'placement_under_test', where)
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_MELOTTS, build='cuda')
    _spec_with(monkeypatch, 'melotts', tool_module='placement_under_test',
               tool_placement='place')
    rig.vram.free = 4.0
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    _measured(rig, monkeypatch, eng, mod.BACKEND_MELOTTS, FALLS_BEHIND)
    ladder = mod._get_lang_preference('en')
    assert ladder.index(mod.BACKEND_MELOTTS) < ladder.index(mod.BACKEND_PIPER), ladder


def test_a_measure_on_the_gpu_does_not_place_a_voice_through_audio_cpp(rig, monkeypatch):
    """Only its CPU row is read for speed: on its CPU build audio.cpp runs on
    the CPU, and a GPU build is ordered by the room HARTOS places it by."""
    mod = rig.mod
    _english_engines_installed(rig, monkeypatch)
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO)
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    monkeypatch.setattr(mod, '_engine', eng)
    eng._speech_cost = {mod.BACKEND_KOKORO: {'en': {'cuda': dict(FALLS_BEHIND)}}}
    assert not mod._falls_behind_playback(mod.BACKEND_KOKORO)
    eng._speech_cost = {mod.BACKEND_KOKORO: {'en': {'cpu': dict(FALLS_BEHIND)}}}
    assert mod._falls_behind_playback(mod.BACKEND_KOKORO)


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_running_kokoro_through_audio_cpp_speaks_its_line_on_a_full_gpu(rig, monkeypatch, entry):
    """Review rv_K1211 finding 1: its running worker reads as 'cuda' to the
    speaking path, as one on CPU torch does; with 0.3 GB free it still says the
    line itself (test_a_running_kokoro_without_headroom_hands_an_english_line_to_piper
    is the same line with no audio.cpp: Piper says it)."""
    mod = rig.mod
    _through_audio_cpp(rig, monkeypatch, mod.BACKEND_KOKORO)
    eng = rig.start(mod.BACKEND_KOKORO, 'en', on_cuda=True)
    rig.vram.free = NO_ROOM_GB
    assert _speak(rig, eng, entry, EN, 'en') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_KOKORO, EN, 'en')]


# #305 (installed #52, 15 Dec): Nunba's kokoro/en/cpu speech cost was measured
# on 5 Dec by the old Python pipeline (per_char 0.0346 s for 0.0622 s of audio:
# real time).  Kokoro now speaks through audio.cpp, whose CPU build is 1.95x
# slower than real time on a loaded CPU (kokoro_tool.py), yet the old row stood
# as its speed: the handshake never measured again (a row was on file) and the
# ladder kept Kokoro first.  A cost belongs to the install it was measured on,
# by the rule a demotion already follows (_install_fingerprint +
# _audio_cpp_set_up_since): a row from before an audio.cpp set-up is not its
# speed, so the voice is unmeasured and the existing handshake measures it.

import tts.tts_engine as _te  # noqa: E402

# conftest hides every install (_install_fingerprint gives ''); these tests
# need the real one, over a venv tree of their own (as
# tests/test_a_repaired_voice_comes_back.py gives it back).
_REAL_FINGERPRINT = _te._install_fingerprint


def _set_up_audio_cpp(rig, monkeypatch, tmp_path, backend):
    """audio.cpp set up for ``backend`` with a server and GGUF on disk
    (_through_audio_cpp), so audio_cpp.installed_stamp gives it a stamp, and
    the real install fingerprint over an empty venv tree of this test's own."""
    import core.venv_paths as venv_paths
    venvs = tmp_path / 'venvs'
    venvs.mkdir(exist_ok=True)
    monkeypatch.setenv('NUNBA_VENV_ROOT_OVERRIDE', str(venvs))
    # The cached venv root is found again under the override, and the
    # cache this test found is put back after it.
    monkeypatch.setattr(venv_paths, '_VENV_ROOT_CACHE', None)
    monkeypatch.setattr(rig.mod, '_install_fingerprint', _REAL_FINGERPRINT)
    _through_audio_cpp(rig, monkeypatch, backend, on_disk=tmp_path)


def test_a_cpu_cost_from_before_the_audio_cpp_set_up_is_not_its_speed(rig, monkeypatch, tmp_path):
    mod = rig.mod
    _set_up_audio_cpp(rig, monkeypatch, tmp_path, mod.BACKEND_KOKORO)
    eng = rig.start(mod.BACKEND_KOKORO, 'en')
    monkeypatch.setattr(mod, '_engine', eng)
    # The 5 Dec row: written before rows carried 'on'.
    eng._speech_cost = {mod.BACKEND_KOKORO: {'en': {'cpu': dict(KEEPS_UP)}}}
    assert eng.speech_cost_on_file(mod.BACKEND_KOKORO, 'en', any_device=True) is None
    # The old row says nothing about falling behind either way.
    eng._speech_cost = {mod.BACKEND_KOKORO: {'en': {'cpu': dict(FALLS_BEHIND)}}}
    assert not mod._falls_behind_playback(mod.BACKEND_KOKORO)


def test_a_cost_measured_on_the_audio_cpp_set_up_is_its_speed(rig, monkeypatch, tmp_path):
    mod = rig.mod
    _set_up_audio_cpp(rig, monkeypatch, tmp_path, mod.BACKEND_KOKORO)
    eng = rig.start(mod.BACKEND_KOKORO, 'en')
    monkeypatch.setattr(mod, '_engine', eng)
    monkeypatch.setattr(eng, 'speaks_on', lambda b: 'cpu')
    monkeypatch.setattr(eng, '_save_persisted_demotions', lambda: None)
    f = FALLS_BEHIND
    assert eng.record_speech_cost(mod.BACKEND_KOKORO, 'en', f['per_call_s'],
                                  f['per_char_s'], f['audio_per_char_s'])
    row = eng.speech_cost_on_file(mod.BACKEND_KOKORO, 'en')
    assert row is not None and row['per_call_s'] == f['per_call_s']
    assert mod._falls_behind_playback(mod.BACKEND_KOKORO)


def test_a_new_audio_cpp_build_makes_the_voice_unmeasured_again(rig, monkeypatch, tmp_path):
    """A build swapped in place (CPU -> CUDA at first start of #52) keeps the
    server's path but not its stamp: the cost measured on the old build goes."""
    import os
    mod = rig.mod
    _set_up_audio_cpp(rig, monkeypatch, tmp_path, mod.BACKEND_KOKORO)
    eng = rig.start(mod.BACKEND_KOKORO, 'en')
    monkeypatch.setattr(mod, '_engine', eng)
    monkeypatch.setattr(eng, 'speaks_on', lambda b: 'cpu')
    monkeypatch.setattr(eng, '_save_persisted_demotions', lambda: None)
    f = KEEPS_UP
    eng.record_speech_cost(mod.BACKEND_KOKORO, 'en', f['per_call_s'], f['per_char_s'],
                           f['audio_per_char_s'])
    srv = tmp_path / 'audiocpp_server.exe'
    st = os.stat(srv)
    os.utime(srv, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
    assert eng.speech_cost_on_file(mod.BACKEND_KOKORO, 'en') is None


def test_the_saved_cost_keeps_the_install_it_was_measured_on():
    from tts import tts_engine as te
    raw = {'kokoro': {'en': {'cpu': dict(KEEPS_UP, on='|audiocpp:1:2')}}}
    assert te._speech_costs_read(raw)['kokoro']['en']['cpu']['on'] == '|audiocpp:1:2'


def test_a_voice_never_on_audio_cpp_keeps_its_old_cost(rig, monkeypatch):
    """No audio.cpp set-up: nothing about the install moved, and a row from
    before the field existed is still the voice's speed."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    monkeypatch.setattr(mod, '_engine', eng)
    eng._speech_cost = {mod.BACKEND_PIPER: {'en': {'cpu': dict(FALLS_BEHIND)}}}
    assert eng.speech_cost_on_file(mod.BACKEND_PIPER, 'en', any_device=True) is not None
    assert mod._falls_behind_playback(mod.BACKEND_PIPER)
