"""Piper speaks a male avatar's English in a male voice (#123).

Owner, 12-08: with no cloning, the voice keeps the agent's gender.  The avatar's
gender already reaches every engine with the line (voice_gender, d0086158), but
Piper, the voice that speaks English on this desktop (#37: kokoro demoted, every
GPU voice short of room), ignored it: Einstein spoke in Amy's voice.  Piper has a
male English voice in its own list (en_GB-alan-medium); the language's voice of
the avatar's gender is chosen when Piper has one, and the language's own voice
speaks when it has none or it cannot be fetched (never another language's).

Nothing here reaches the network or the real voices folder: Piper itself is a
stand-in that records the voice it was asked for.

    python -m pytest tests/test_piper_speaks_in_the_avatars_gender.py -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

AMY, ALAN = 'en_US-amy-medium', 'en_GB-alan-medium'


@pytest.mark.parametrize('gender, voice', [('male', ALAN), ('female', AMY), (None, AMY)])
def test_the_english_voice_follows_the_avatars_gender(gender, voice):
    from tts.piper_tts import voice_for_lang
    assert voice_for_lang('en', gender=gender) == voice
    assert voice_for_lang('en-US', gender=gender) == voice


def test_a_language_with_one_voice_keeps_it_whatever_the_gender():
    from tts.piper_tts import voice_for_lang
    assert voice_for_lang('hi', gender='female') == voice_for_lang('hi')


class _Piper:
    """PiperTTS's place: which voices are on disk, which can be fetched, and
    the voice each line was spoken in."""

    def __init__(self, installed, reachable, offline_raises=False):
        self.installed, self.reachable, self.spoken, self.fetched = set(installed), set(reachable), [], []
        self.offline_raises = offline_raises

    def is_voice_installed(self, voice_id):
        return voice_id in self.installed

    def download_voice(self, voice_id, *_a, **_k):
        if voice_id not in self.reachable:
            if self.offline_raises:
                raise OSError(f'{voice_id}: offline')
            return False  # PiperTTS.download_voice's own way of failing
        self.fetched.append(voice_id)
        self.installed.add(voice_id)
        return True

    def synthesize(self, text, output_path=None, speed=1.0, voice_id=None, **_k):
        self.spoken.append(voice_id)
        return output_path


def _lazy_piper(piper):
    from tts.tts_engine import _LazyPiper
    lazy = _LazyPiper()
    lazy._tts = piper
    return lazy


def test_a_male_avatars_english_line_is_spoken_by_the_male_voice(tmp_path):
    piper = _Piper(installed={AMY}, reachable={ALAN})
    out = str(tmp_path / 'line.wav')
    assert _lazy_piper(piper).synthesize('Imagination is everything.', output_path=out,
                                         language='en', voice_gender='male') == out
    assert piper.spoken == [ALAN]
    assert piper.fetched == [ALAN]


@pytest.mark.parametrize('offline_raises', [False, True], ids=['fetch-returns-false', 'fetch-raises'])
def test_with_the_male_voice_out_of_reach_the_line_is_still_spoken_in_english(tmp_path, offline_raises):
    """Offline, the male voice not on disk: Amy speaks the line, as before,
    rather than no voice at all."""
    piper = _Piper(installed={AMY}, reachable=set(), offline_raises=offline_raises)
    out = str(tmp_path / 'line.wav')
    assert _lazy_piper(piper).synthesize('Imagination is everything.', output_path=out,
                                         language='en', voice_gender='male') == out
    assert piper.spoken == [AMY]


def test_a_voice_the_caller_names_is_kept(tmp_path):
    piper = _Piper(installed={AMY, ALAN}, reachable=set())
    _lazy_piper(piper).synthesize('Hello.', output_path=str(tmp_path / 'l.wav'),
                                  language='en', voice=AMY, voice_gender='male')
    assert piper.spoken == [AMY]


def test_no_gender_keeps_the_languages_voice(tmp_path):
    piper = _Piper(installed={AMY}, reachable={ALAN})
    _lazy_piper(piper).synthesize('Hello.', output_path=str(tmp_path / 'l.wav'), language='en')
    assert piper.spoken == [AMY]
    assert piper.fetched == []
