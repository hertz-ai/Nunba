"""A reply keeps the voice it started with while other models load and unload (#190).

Owner, 8 Dec 2026: "singing model loading unloading, infact any model loading
unloading shd not affect the realtime speech at the same time the realtime
speech shd not regress to different voice a[part from what avatar expects".

Three ways a line changed voice or was cut, read in tts/tts_engine.py:

1. The voice speaking a line was not held while it spoke.  The model
   lifecycle's own "in use" mark (ModelLifecycleManager.inference_guard,
   ModelState.in_use) is what every swap, pressure and idle path skips, and
   nothing in the speech engine took it, so a model loaded for a song could
   stop the voice's worker in the middle of a sentence, and the sentence went
   to another voice.
2. A voice whose venv holds the CPU torch build (_gpu_voice_on_cpu_torch) runs
   on the CPU whatever the GPU has, so another model's load takes nothing from
   it.  Its running worker reads as on 'cuda', though, and its line went to
   another voice whenever a load left the GPU with under 0.4 GB: Indic Parler,
   Rumi's female Tamil voice, handed its line to the rest of the Tamil ladder.
3. A voice that failed handed its line to the ladder without the avatar's
   recorded sample, so a cloning voice next on the ladder spoke in its own
   default voice instead of the avatar's.

The rig is the one in test_tts_cpu_capable_engine_speaks_without_vram.py:
real TTSEngine paths, stand-ins only at the edges.

    python -m pytest tests/test_a_reply_keeps_its_voice_through_a_model_load.py -q
"""
import contextlib
import sys

import pytest

from tests.test_tts_cpu_capable_engine_speaks_without_vram import (  # noqa: F401  (rig is a fixture)
    EN,
    LIVE_FREE_GB,
    NO_ROOM_GB,
    TA,
    _speak,
    _torch_build,
    rig,
)


def _record_holds(rig, events):
    """The lifecycle manager's in-use mark, recorded: (enter|exit, model, lines spoken so far)."""
    mgr = sys.modules['integrations.service_tools.model_lifecycle'].get_model_lifecycle_manager()

    @contextlib.contextmanager
    def inference_guard(name, counts_as_use=True):
        events.append(('enter', name, len(rig.log.spoken)))
        try:
            yield
        finally:
            events.append(('exit', name, len(rig.log.spoken)))

    mgr.inference_guard = inference_guard


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_the_voice_is_held_in_use_while_it_speaks_its_line(rig, entry):
    """mms_tts speaks a Tamil line: it is marked in use (by the name the
    lifecycle tracks it under) before it starts and until its audio is back,
    so no model load can stop it mid-line."""
    mod = rig.mod
    events = []
    _record_holds(rig, events)
    eng = rig.start(mod.BACKEND_MMS_TTS, 'ta', on_cuda=True)
    rig.vram.free = LIVE_FREE_GB
    assert _speak(rig, eng, entry, TA, 'ta') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_MMS_TTS, TA, 'ta')]
    name = eng._get_lifecycle_name(mod.BACKEND_MMS_TTS)
    assert name
    assert events == [('enter', name, 0), ('exit', name, 1)]


def test_a_voice_with_no_worker_to_keep_takes_no_hold(rig):
    """Piper has no model the lifecycle tracks: it speaks with no hold taken."""
    mod = rig.mod
    events = []
    _record_holds(rig, events)
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    assert _speak(rig, eng, 'line', EN, 'en') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_PIPER, EN, 'en')]
    assert events == []


@pytest.mark.parametrize('voice, lang, text', [('indic_parler', 'ta', TA), ('kokoro', 'en', EN)],
                         ids=['indic_parler-tamil', 'kokoro-english'])
@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_voice_on_cpu_torch_speaks_its_own_line_when_a_load_fills_the_gpu(rig, entry, voice, lang, text):
    """The voice speaking has its worker running and its venv holds the CPU
    torch build, so it runs on the CPU and a load takes nothing from it; a
    model load leaves 0.3 GB on the GPU.  It speaks its line itself.  Before,
    the line went to another voice: Indic Parler (GPU only by the registry,
    Rumi's female Tamil voice) handed it to the Tamil ladder, and kokoro to
    Piper."""
    mod = rig.mod
    _torch_build(rig, voice, '2.14.1+cpu')
    eng = rig.start(voice, lang, on_cuda=True)
    rig.vram.free = NO_ROOM_GB
    assert _speak(rig, eng, entry, text, lang) == rig.out
    assert rig.log.spoken == [(voice, text, lang)]
    assert eng._active_backend == voice


@pytest.mark.parametrize('torch_build', [None, '2.14.1+cu124'], ids=['no-venv-torch', 'gpu-torch'])
def test_a_voice_on_the_gpu_without_headroom_still_hands_the_line_on(rig, torch_build):
    """The rule of f885318e holds for a voice that does use the GPU: with
    0.3 GB free its English line goes to Piper, and it stays selected."""
    mod = rig.mod
    if torch_build:
        _torch_build(rig, mod.BACKEND_KOKORO, torch_build)
    eng = rig.start(mod.BACKEND_KOKORO, 'en', on_cuda=True)
    rig.vram.free = NO_ROOM_GB
    assert _speak(rig, eng, 'line', EN, 'en') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_PIPER, EN, 'en')]
    assert eng._active_backend == mod.BACKEND_KOKORO


def _cloner_fails(rig, monkeypatch, ladder):
    """f5 (a cloning voice) is selected for English and raises on its line;
    the ladder after it is ``ladder``.  Returns (engine, sample, voices heard
    by each voice that spoke)."""
    mod = rig.mod
    monkeypatch.setitem(mod._FALLBACK_LANG_ENGINE_PREFERENCE, 'en', [mod.BACKEND_F5] + ladder)
    monkeypatch.setattr(mod, '_LADDER_FILTER_CACHE', {})
    heard = {}
    base = mod._SubprocessTTSBackend

    class _Heard(base):
        def synthesize(self, text, output_path=None, language=None, **k):
            heard[self.engine_id] = k.get('voice')
            return super().synthesize(text, output_path=output_path, language=language, **k)

    monkeypatch.setattr(mod, '_SubprocessTTSBackend', _Heard)
    monkeypatch.setattr(mod, '_LazyPiper', lambda: _Heard(mod.BACKEND_PIPER))
    eng = rig.start(mod.BACKEND_F5, 'en')
    eng._backends = {mod.BACKEND_F5: _Heard(mod.BACKEND_F5)}

    def _raise(*_a, **_k):
        raise RuntimeError('f5: worker died at import')

    eng._backends[mod.BACKEND_F5].synthesize = _raise
    rig.vram.free = 16.0
    sample = rig.out + '.sample.wav'
    with open(sample, 'wb') as f:
        f.write(b'RIFF')
    return eng, sample, heard


def test_a_cloning_voice_next_on_the_ladder_speaks_with_the_avatars_sample(rig, monkeypatch):
    """f5 fails; NeuTTS Air, a cloning voice, is next: it speaks the line in
    the avatar's recorded voice, not its own default."""
    mod = rig.mod
    eng, sample, heard = _cloner_fails(rig, monkeypatch, [mod.BACKEND_NEUTTS_AIR, mod.BACKEND_PIPER])
    assert eng.synthesize(EN, output_path=rig.out, voice=sample, language='en') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_NEUTTS_AIR, EN, 'en')]
    assert heard == {mod.BACKEND_NEUTTS_AIR: sample}


def test_a_voice_that_does_not_clone_is_not_given_the_sample(rig, monkeypatch):
    """f5 fails and Piper is next: Piper cannot clone, so it is not handed a
    sample path as its voice (it names a Piper model) and speaks as before."""
    mod = rig.mod
    eng, sample, heard = _cloner_fails(rig, monkeypatch, [mod.BACKEND_PIPER])
    assert eng.synthesize(EN, output_path=rig.out, voice=sample, language='en') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_PIPER, EN, 'en')]
    assert heard == {mod.BACKEND_PIPER: None}


def test_a_named_preset_is_not_handed_to_a_cloning_voice(rig, monkeypatch):
    """A voice given by name (a preset such as kokoro's 'am_adam') is not a
    recording: a cloning voice next on the ladder is not given it."""
    mod = rig.mod
    eng, _sample, heard = _cloner_fails(rig, monkeypatch, [mod.BACKEND_NEUTTS_AIR, mod.BACKEND_PIPER])
    assert eng.synthesize(EN, output_path=rig.out, voice='am_adam', language='en') == rig.out
    assert heard == {mod.BACKEND_NEUTTS_AIR: None}
