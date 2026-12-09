"""A voice's first check never holds a reply's voice (#224).

Live 8 Dec 2026, build #37: the background first check of DviTTS-Nano began at
22:52:46 IST (its probe, then three speed-measure lines of 47, 95 and 191
characters, about 0.22 s a character on the CPU).  A reply came at 22:54:15;
Piper was selected for its English at once, but its first sentence came back
43 s later (synth_ms=43313), right after "TTS: first check of dvitts_nano:
passed" at 22:54:58.

Every line, the check's own included, was spoken under the engine's one
_synth_lock, so the reply's line waited for the check's line.  The lock is
there because a model is not safe to call from two threads at once; a voice in
its own worker process is serialised by that worker (gpu_worker's request
lock), so a check's line on such a voice does not take the engine's lock and
a reply in another voice is not kept waiting.  A reply's own lines, and any
line on a voice inside this process, still take it.

The rig is the one in test_tts_cpu_capable_engine_speaks_without_vram.py.

    python -m pytest tests/test_a_voice_check_never_holds_a_reply.py -q
"""
import threading

from tests.test_tts_cpu_capable_engine_speaks_without_vram import (  # noqa: F401  (rig is a fixture)
    EN,
    rig,
)

HI = 'नमस्ते, मैं नुन्बा हूँ।'


def _check_line_running(rig, measure_flag):
    """A check's line in DviTTS-Nano's worker that does not finish until
    ``release`` is set; it runs on its own thread with the check's flag set
    (measure_line sets ``measure``, the probe sets ``probe``)."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_DVITTS_NANO, 'hi',
                    loaded=[mod.BACKEND_DVITTS_NANO, mod.BACKEND_PIPER])
    started, release = threading.Event(), threading.Event()
    check_voice = eng._backends[mod.BACKEND_DVITTS_NANO]
    plain = check_voice.synthesize

    def slow(text, output_path=None, language=None, **k):
        started.set()
        release.wait(10)
        return plain(text, output_path=output_path, language=language, **k)

    check_voice.synthesize = slow

    def run():
        setattr(eng._line, measure_flag[0], measure_flag[1])
        try:
            eng._speak_with_active_engine(HI, rig.out + '.check.wav', None, 'hi')
        finally:
            setattr(eng._line, measure_flag[0], None if measure_flag[0] == 'probe' else False)

    check = threading.Thread(target=run, daemon=True)
    check.start()
    assert started.wait(5)
    return eng, check, release


def _reply_line(rig, eng):
    """A reply's English line on Piper, on its own thread; returns (thread, result)."""
    mod = rig.mod
    eng._active_backend = mod.BACKEND_PIPER
    eng._language = 'en'
    result = {}

    def run():
        result['path'] = eng._speak_with_active_engine(EN, rig.out, None, 'en')

    reply = threading.Thread(target=run, daemon=True)
    reply.start()
    return reply, result


def test_a_reply_is_spoken_while_a_measure_line_of_another_voice_runs(rig):
    mod = rig.mod
    eng, check, release = _check_line_running(rig, ('measure', True))
    try:
        reply, result = _reply_line(rig, eng)
        reply.join(5)
        assert not reply.is_alive(), 'the reply waited for the check line'
        assert result['path'] == rig.out
        assert (mod.BACKEND_PIPER, EN, 'en') in rig.log.spoken
    finally:
        release.set()
        check.join(5)
    assert (mod.BACKEND_DVITTS_NANO, HI, 'hi') in rig.log.spoken


def test_a_reply_is_spoken_while_a_probe_line_of_another_voice_runs(rig):
    mod = rig.mod
    eng, check, release = _check_line_running(rig, ('probe', 'dvitts_nano'))
    try:
        reply, result = _reply_line(rig, eng)
        reply.join(5)
        assert not reply.is_alive(), 'the reply waited for the probe line'
        assert result['path'] == rig.out
    finally:
        release.set()
        check.join(5)


def test_two_reply_lines_still_take_turns(rig):
    """A reply's lines keep the lock: a second reply line waits for the first."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    piper = eng._backends[mod.BACKEND_PIPER]
    plain = piper.synthesize
    started, release = threading.Event(), threading.Event()
    calls = []

    def slow(text, output_path=None, language=None, **k):
        calls.append(text)
        if len(calls) == 1:
            started.set()
            release.wait(10)
        return plain(text, output_path=output_path, language=language, **k)

    piper.synthesize = slow
    first = threading.Thread(
        target=lambda: eng._speak_with_active_engine(EN, rig.out, None, 'en'), daemon=True)
    first.start()
    assert started.wait(5)
    second = threading.Thread(
        target=lambda: eng._speak_with_active_engine('Second line.', rig.out + '.2.wav', None, 'en'),
        daemon=True)
    second.start()
    second.join(0.5)
    try:
        assert second.is_alive(), 'two reply lines ran at once'
    finally:
        release.set()
        first.join(5)
        second.join(5)
    assert calls == [EN, 'Second line.']
