"""#123 (review rv_P_voice): setup fetches Piper's default voice AND the other
gender's voice of the same language.

A male agent with no voice sample speaks English in Piper's male voice
(voice_for_lang(..., gender='male') -> en_GB-alan-medium, 63 MB).  Setup
fetched only the default (en_US-amy-medium, female), so that agent's first
English line waited for a download: the 12-06 realtime rule says a reply never
waits for a fetch.  desktop/ai_installer.AIInstaller._install_piper_voice is the
one setup step that fetches Piper voices; it now fetches both.
"""

from __future__ import annotations

import pytest


class _Piper:
    """PiperTTS as the setup step uses it: which voices are on disk, and fetches."""

    def __init__(self, installed=(), fails=()):
        self.installed = set(installed)
        self.fails = set(fails)
        self.fetched = []

    def __call__(self):
        return self

    def is_voice_installed(self, voice_id):
        return voice_id in self.installed

    def download_voice(self, voice_id, *a, **k):
        self.fetched.append(voice_id)
        if voice_id in self.fails:
            return False
        self.installed.add(voice_id)
        return True


@pytest.fixture
def setup(monkeypatch):
    from desktop import ai_installer
    from tts import piper_tts

    def _make(**kw):
        piper = _Piper(**kw)
        monkeypatch.setattr(piper_tts, 'PiperTTS', piper)
        inst = ai_installer.AIInstaller.__new__(ai_installer.AIInstaller)
        inst._report_progress = lambda *a, **k: None
        return inst, piper
    return _make


def _twin():
    from tts.piper_tts import DEFAULT_VOICE, VOICE_PRESETS, voice_for_lang
    other = {'female': 'male', 'male': 'female'}[VOICE_PRESETS[DEFAULT_VOICE]['gender']]
    return voice_for_lang(VOICE_PRESETS[DEFAULT_VOICE]['language'], gender=other)


def test_the_other_gender_of_the_default_language_is_a_different_voice():
    from tts.piper_tts import DEFAULT_VOICE, VOICE_PRESETS
    twin = _twin()
    assert twin != DEFAULT_VOICE
    assert VOICE_PRESETS[twin]['gender'] != VOICE_PRESETS[DEFAULT_VOICE]['gender']


def test_setup_fetches_the_default_voice_and_its_other_gender(setup):
    from tts.piper_tts import DEFAULT_VOICE
    inst, piper = setup()
    ok, _ = inst._install_piper_voice()
    assert ok is True
    assert piper.fetched == [DEFAULT_VOICE, _twin()]


def test_a_voice_on_disk_is_not_fetched_again(setup):
    from tts.piper_tts import DEFAULT_VOICE
    inst, piper = setup(installed={DEFAULT_VOICE})
    inst._install_piper_voice()
    assert piper.fetched == [_twin()]


def test_both_on_disk_fetches_nothing(setup):
    from tts.piper_tts import DEFAULT_VOICE
    inst, piper = setup(installed={DEFAULT_VOICE, _twin()})
    ok, msg = inst._install_piper_voice()
    assert (ok, piper.fetched) == (True, [])
    assert msg == "Already downloaded"


def test_the_second_voice_failing_does_not_fail_the_step(setup):
    """The default voice speaks every language Piper has; the twin is a head start."""
    inst, piper = setup(fails={_twin()})
    ok, _ = inst._install_piper_voice()
    assert ok is True


def test_the_default_voice_failing_still_fails_the_step(setup):
    from tts.piper_tts import DEFAULT_VOICE
    inst, piper = setup(fails={DEFAULT_VOICE})
    ok, _ = inst._install_piper_voice()
    assert ok is False
