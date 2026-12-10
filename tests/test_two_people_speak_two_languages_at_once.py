"""Two people on one desktop, two languages at once: each line is spoken in its own language by
its own language's voice (#261).

Owner, 10 Dec ~17:25 IST: "what if tyhe child is speaking in tamil from android path and desktop
user persona is talking in english, they share the same compute (desktop) for different persona
agents".  The child's Tamil reply (from the tablet) and the desktop user's English reply share
the one TTSEngine.  synthesize() switched the engine's shared language and active voice for each
line (set_language) and then read them back, outside the engine's lock: an English line that
switched in between left the Tamil line to be spoken by Piper as 'en'.  Owner's #192 rule: a TTS
job is self-contained.  A line now keeps its own language and the voice set_language chose for
it (set_language returns it), whatever another line switches meanwhile.  The voice is still
chosen only when the language changes, as before: a line in the language already set runs no
choice (review rv_p261 F1: the choice can make room on the GPU and start installs).

Real synthesize, _synth_speech_segment, _speak_with_active_engine and the selector; the rig of
test_tts_cpu_capable_engine_speaks_without_vram stands in at the edges.

    python -m pytest tests/test_two_people_speak_two_languages_at_once.py -q
"""
import threading

import pytest

from tests.test_tts_cpu_capable_engine_speaks_without_vram import (  # noqa: F401  (rig is a fixture)
    EN,
    TA,
    _speak,
    rig,
)


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_tamil_line_and_an_english_line_that_overlap_keep_their_own_voices(rig, entry):
    """The child's Tamil line is between its voice's choice and its speech when the desktop
    user's English line is spoken.  Each is spoken by its own voice, in its own language."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en', loaded=[mod.BACKEND_PIPER, mod.BACKEND_MMS_TTS])
    tamil_waits, english_done = threading.Event(), threading.Event()
    ensure = eng._ensure_initialized

    def _ensure_initialized():
        # The Tamil line pauses here, after its voice was chosen, until the English line is done.
        if threading.current_thread().name == 'child-tamil' and not tamil_waits.is_set():
            tamil_waits.set()
            english_done.wait(5)
        return ensure()
    eng._ensure_initialized = _ensure_initialized

    said = {}
    child = threading.Thread(
        target=lambda: said.setdefault('ta', _speak(rig, eng, entry, TA, 'ta')),
        name='child-tamil', daemon=True)
    child.start()
    assert tamil_waits.wait(5)
    said['en'] = _speak(rig, eng, entry, EN, 'en')
    english_done.set()
    child.join(10)
    assert not child.is_alive()

    assert sorted(rig.log.spoken) == sorted([(mod.BACKEND_MMS_TTS, TA, 'ta'),
                                             (mod.BACKEND_PIPER, EN, 'en')])
    assert said == {'ta': rig.out, 'en': rig.out}


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_lines_in_the_language_already_set_run_no_voice_choice(rig, monkeypatch, entry):
    """One person's lines in one language choose no voice again (the choice can make GPU room
    and start installs, review rv_p261 F1); they are said by the voice set for it."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    chosen = []
    choose = eng._select_backend_for_language
    monkeypatch.setattr(eng, '_select_backend_for_language',
                        lambda lang='en': chosen.append(lang) or choose(lang))
    for _ in range(2):
        assert _speak(rig, eng, entry, EN, 'en') == rig.out
    assert chosen == []
    assert rig.log.spoken == [(mod.BACKEND_PIPER, EN, 'en')] * 2


def test_a_line_whose_voice_is_not_up_still_starts_it(rig):
    """A Tamil line with no Tamil voice up starts mms_tts through set_language, as before."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    assert _speak(rig, eng, 'line', TA, 'ta') == rig.out
    assert rig.log.spoken == [(mod.BACKEND_MMS_TTS, TA, 'ta')]
    assert eng.language == 'ta'
