"""A word said on its own is said slowly (#203).

Owner, 12-08 ~18:55 IST: "we already do segment the audio by language and merge as well
for 1 words the TTS shd stress and speak slowly e.g. for language learning".  A word taught
in another language is its own part already (language_segmenter.segment: "The word for
water is தண்ணீர்." gives the Tamil word a part of its own), and a line can be one word (a
flashcard, a one-word answer).  Such a part is said at ONE_WORD_PACE of the pace the line
asks for (the engine's own pace when it asks none), by the selected voice and by any voice
of the ladder that says it instead.  A part of several words keeps its pace, and a script
written without spaces (Chinese, Thai) is never taken for one word.

    python -m pytest tests/test_a_single_word_is_said_slowly.py -q
"""
import pytest

from tests.test_tts_cpu_capable_engine_speaks_without_vram import (  # noqa: F401  (rig is a fixture)
    EN,
    LIVE_FREE_GB,
    _speak,
    rig,
)

WORD_EN, WORD_TA = 'Water.', 'தண்ணீர்'


def _asked(mod, entry):
    """The pace a line asks for on this entry: synthesize() applies the speed profile
    (_get_default_speed, 'balanced' x1.10) when the caller names none; a segment asks none."""
    return mod._get_default_speed() if entry == 'line' else None


def _slow(mod, entry):
    return pytest.approx((_asked(mod, entry) or 1.0) * mod.ONE_WORD_PACE)


def _paces(rig, eng, monkeypatch):
    """(voice, text, speed asked) for every line a voice says."""
    paces = []
    cls = type(next(iter(eng._backends.values())))
    said = cls.synthesize

    def synthesize(self, text, output_path=None, language=None, **k):
        paces.append((self.engine_id, text, k.get('speed')))
        return said(self, text, output_path=output_path, language=language, **k)
    monkeypatch.setattr(cls, 'synthesize', synthesize)
    return paces


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_word_on_its_own_is_said_slowly(rig, monkeypatch, entry):
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    paces = _paces(rig, eng, monkeypatch)
    assert _speak(rig, eng, entry, WORD_EN, 'en') == rig.out
    assert paces == [(mod.BACKEND_PIPER, WORD_EN, _slow(mod, entry))]
    assert mod.ONE_WORD_PACE < 1.0


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_taught_tamil_word_is_said_slowly(rig, monkeypatch, entry):
    mod = rig.mod
    eng = rig.start(mod.BACKEND_MMS_TTS, 'ta')
    rig.vram.free = LIVE_FREE_GB
    paces = _paces(rig, eng, monkeypatch)
    assert _speak(rig, eng, entry, WORD_TA, 'ta') == rig.out
    assert paces == [(mod.BACKEND_MMS_TTS, WORD_TA, _slow(mod, entry))]


def test_a_word_the_line_paced_is_slower_still(rig, monkeypatch):
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    paces = _paces(rig, eng, monkeypatch)
    eng.synthesize(WORD_EN, output_path=rig.out, language='en', speed=0.8)
    assert paces == [(mod.BACKEND_PIPER, WORD_EN, pytest.approx(0.8 * mod.ONE_WORD_PACE))]


def test_the_voice_of_the_ladder_says_the_word_slowly_too(rig, monkeypatch):
    """Piper is selected and has no Tamil voice: mms_tts says the word, at its pace."""
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'ta')
    paces = _paces(rig, eng, monkeypatch)
    assert eng._synth_speech_segment(WORD_TA, 'ta', rig.out) == rig.out
    assert paces[-1] == (mod.BACKEND_MMS_TTS, WORD_TA, mod.ONE_WORD_PACE)


@pytest.mark.parametrize('entry', ['line', 'segment'])
def test_a_sentence_keeps_its_pace(rig, monkeypatch, entry):
    mod = rig.mod
    eng = rig.start(mod.BACKEND_PIPER, 'en')
    paces = _paces(rig, eng, monkeypatch)
    _speak(rig, eng, entry, EN, 'en')
    assert paces == [(mod.BACKEND_PIPER, EN, _asked(mod, entry))]


@pytest.mark.parametrize('text, one', [
    ('Water.', True), ('  water  ', True), (WORD_TA, True), ('"Agua!"', True), ('5', True),
    ('Hello there.', False), ('...', False), ('', False), (None, False),
    ('我喜欢喝水。', False), ('ภาษาไทย', False), ('みず', False),
])
def test_what_counts_as_one_word(text, one):
    from tts import tts_engine
    assert tts_engine._one_word(text) is one
