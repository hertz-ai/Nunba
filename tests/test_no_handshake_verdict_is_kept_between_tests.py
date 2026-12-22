"""No voice handshake verdict is kept from one test for the next.

tts_handshake keeps each (voice, language) verdict for the process, and the
TTS ladder reads it: a voice one test failed was left out of what a later
test's ladder picked, in another file (#108: ten TTS ladder tests on CI).
tests/conftest.py clears the verdicts before every test.  The two tests run
in file order: the first leaves a failed verdict, the second must not see it.
"""
import types

from tts import tts_handshake


def test_a_test_leaves_a_failed_verdict_behind():
    tts_handshake._cache[('piper', 'en')] = types.SimpleNamespace(ok=False)
    assert tts_handshake.is_known_failed('piper')


def test_the_next_test_starts_with_no_verdict():
    assert not tts_handshake.is_known_failed('piper')
    assert tts_handshake._cache == {}
