"""No test plays the greeting on the machine's real speaker.

A handshake that passes plays "Hey, I'm Nunba. Can you hear me?" on the
default output device (tts/tts_handshake.py _play_locally, sounddevice, not
blocking).  About 20 test files reach run_handshake and most leave play_audio
at its default.  On 10 Dec 2026 the owner heard that line stutter on his
speakers three times, once per Nunba TTS pytest run: each new play cut the
one before it.  tests/conftest.py's _no_real_speaker stands in for
_play_locally in every test; this file pins it.

The test itself is silent with or without that fixture: sounddevice and
soundfile are stand-ins here, so the only thing a call can reach is a list.
"""
import sys
import types

from tests.test_tts_handshake import _ValidWavEngine


def _device_calls(monkeypatch):
    """Put a counting sounddevice (and a soundfile that reads nothing) where
    _play_locally imports them, and return the list its play() fills."""
    calls = []
    device = types.ModuleType('sounddevice')
    device.play = lambda *args, **kwargs: calls.append((args, kwargs))
    files = types.ModuleType('soundfile')
    files.read = lambda path, dtype=None: ([0.0], 22050)
    monkeypatch.setitem(sys.modules, 'sounddevice', device)
    monkeypatch.setitem(sys.modules, 'soundfile', files)
    return calls


def test_a_handshake_that_passes_does_not_reach_the_speaker(monkeypatch):
    """run_handshake as a test that patches nothing calls it: play_audio left
    at its default, a voice that passes.  The device is not called."""
    calls = _device_calls(monkeypatch)
    from tts import tts_handshake
    tts_handshake.invalidate()

    result = tts_handshake.run_handshake(
        _ValidWavEngine(), 'fake_ok', lang='en', timeout_s=5, broadcast=False)

    assert result.ok is True, f"the handshake must pass to get as far as playing: {result.err}"
    assert calls == [], (
        f"a test's handshake called sounddevice.play {len(calls)} time(s): "
        "on a real machine that is the greeting on the owner's speakers")


def test_the_greeting_a_test_would_have_played_is_kept_for_it(monkeypatch, _no_real_speaker):
    """The stand-in keeps the file it was asked to play, so a test can still
    say that the handshake got as far as the speaker."""
    calls = _device_calls(monkeypatch)
    from tts import tts_handshake
    tts_handshake.invalidate()

    result = tts_handshake.run_handshake(
        _ValidWavEngine(), 'fake_ok', lang='en', timeout_s=5, broadcast=False)

    assert _no_real_speaker == [result.audio_path]
    assert calls == []


def test_a_handshake_that_ends_after_its_test_does_not_reach_the_speaker(monkeypatch):
    """An install checks its voice on a background thread
    (TTSEngine._bg_install), and that can end after the test that started it.
    So the stand-in is not taken off at the end of a test: with every patch
    of this test undone, the module still does not hold the real player."""
    from tts import tts_handshake
    monkeypatch.undo()
    assert tts_handshake._play_locally.__module__ != tts_handshake.__name__, (
        "after a test's patches are undone tts_handshake holds its own "
        "_play_locally again: a late thread would play on the real speaker")
