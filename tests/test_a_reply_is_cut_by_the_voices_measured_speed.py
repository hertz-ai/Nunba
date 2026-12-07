"""A reply is cut into clips only where that makes it heard sooner, by what
setup measured of the voice that says it (hevolve-66e6, owner 2026-12-04).

WHAT WENT WRONG (installed #24, Rumi, Tamil, warm mms_tts)
  Owner: "why are we breaking sentences up by full stop for multi language
  for short sentences and then stitch the voice? I got three video with
  three abrupt transitions ... we don't account for number of words before
  chunking for multi language or for speed?"  SentencePipeline cut at every
  sentence end, so a ~70-character reply became four clips, each with its own
  face.  The log (gui_app.log, "TTS sentence N: synth_ms=... chars=...")
  shows the per-call cost dominating: 19 chars took 1797 and 1313 ms, 36
  chars 812, 766 and 750 ms, 149 chars 1313 ms for 9.26 s of audio.  More
  calls cost more time and bought no earlier first audio.

  Owner, on learning each voice's speed from live replies: "this shd be at
  model setup time".

THE RULE
  * Setup measures.  The verify every setup path runs
    (tts_handshake.run_handshake) times the voice, warm, on its greeting and
    on longer lines made of the greeting, then fits one call's cost as
    per_call_s + per_char_s * chars and the audio made per char.  The values
    are kept per voice, language and the device the voice spoke on, in
    tts_state.json, the file setup already writes.  A voice set up before
    this has none; the boot warm-up runs the same measure for it, silently.
    A measure that fails leaves the voice unmeasured, never failed (tests in
    test_the_first_reply_in_an_agents_language_finds_its_voice_warm.py).
  * SentencePipeline reads them.  The first clip takes the next whole
    sentence while that delays the first audio by no more than one call's
    own cost; each later clip takes sentences while making it takes no
    longer than the audio already made ahead of it plays.  No values for the
    voice: one clip per sentence, as before.  A sentence is never cut, and a
    sentence in another language or with a sung part is its own clip.

Real: SentencePipeline, TTSEngine's record, lookup and tts_state.json,
run_handshake and verify_backend_synth, speech_runs, the segmenter.
Faked: the voices (a line takes per_call + per_char * chars on a clock and
makes per-char audio), the clock the handshake reads.
"""
import json
import os
import types
import wave

import pytest
from integrations.channels.media.tts_text_normalizer import speech_runs

from tts import tts_engine, tts_handshake
from tts.language_segmenter import segment
from tts.tts_engine import SentencePipeline, TTSEngine

# The rate the handshake's own duration reader assumes when soundfile is
# missing, so either reader gets the same seconds.
RATE = 22050

RUMI = ('ஐயோ, நான் ருமி! உன்னைக் கேட்கிறேன். தாய்மாருடன் பேசுகிறேன். '
        'மகிழ்ச்சியாக இருக்கிறேன்!')

EINSTEIN = (
    'Albert Einstein was born in Ulm, in the Kingdom of Wurttemberg, in 1879. '
    'As a boy he loved the violin and played Mozart sonatas with his mother. '
    'He worked as a clerk in the patent office in Bern while he wrote his papers. '
    'In 1905 he published four papers that changed how we think about space and time. '
    'One of them explained the photoelectric effect, and it later won him the Nobel Prize. '
    'His general theory of relativity said that mass bends space, and light follows it. '
    'In 1919 an eclipse showed starlight bending near the sun, just as he had said. '
    'He moved to America in 1933 and spent the rest of his life working at Princeton. '
    'He died there in 1955, at the age of seventy six.')

# Voices, as fitted from the 12-03/12-04 logs: warm mms_tts on the CPU
# (36 chars ~776 ms, 149 chars 1313 ms for 9.26 s of audio), and an English
# GPU voice like the one that took 21.4 s for Einstein's 708 characters.
MMS = dict(per_call_s=0.605, per_char_s=0.00475, audio_per_char_s=0.062)
SLOW_GPU = dict(per_call_s=0.8, per_char_s=0.029, audio_per_char_s=0.044)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


def _wav(path, seconds):
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b'\0\0' * int(round(seconds * RATE)))
    return path


class _Loaded:
    """A voice as the engine holds it once loaded: it says the device its
    last line ran on (the worker's answer), as the real adapters do."""

    def __init__(self, device):
        self.spoke_on = device


@pytest.fixture(autouse=True)
def _fresh_handshakes():
    tts_handshake.invalidate()
    yield
    tts_handshake.invalidate()


def _set_up(monkeypatch, voice, device, costs):
    """Run setup's verify for ``voice`` in each language of ``costs``
    ({lang: dict(per_call_s, per_char_s, audio_per_char_s)}), with a voice
    whose lines take per_call + per_char * chars on the handshake's clock.
    Returns what the voice was asked to say."""
    clock = _Clock()
    monkeypatch.setattr(tts_handshake, 'time',
                        types.SimpleNamespace(monotonic=clock.monotonic))
    said = []
    eng = TTSEngine.__new__(TTSEngine)
    eng._backends = {voice: _Loaded(device)}
    eng._active_backend = voice

    def say(text, output_path, language=None, **_k):
        cost = costs[language]
        clock.now += cost['per_call_s'] + cost['per_char_s'] * len(text)
        said.append((language, text))
        return _wav(output_path, cost['audio_per_char_s'] * len(text))

    monkeypatch.setattr(eng, 'synthesize', say)
    monkeypatch.setattr(eng, 'set_backend', lambda backend: True)
    monkeypatch.setattr(eng, 'verify_synth_via_backend',
                        lambda backend, text, path, language=None: say(text, path, language))
    for lang in costs:
        result = tts_handshake.run_handshake(eng, voice, lang=lang,
                                             broadcast=False, play_audio=False)
        assert result.ok, result.err
    return said


def _on_file():
    path = os.environ['NUNBA_TTS_STATE_PATH']
    if not os.path.isfile(path):
        return {}
    with open(path, encoding='utf-8') as f:
        return json.load(f).get('speech_cost') or {}


def _speaking(monkeypatch, voice, lang, device):
    """The engine that speaks, started as a next boot: it reads the file."""
    eng = TTSEngine.__new__(TTSEngine)
    with TTSEngine._state_lock:
        eng._load_persisted_demotions()
    eng._backends = {voice: _Loaded(device)}
    eng._active_backend = voice
    eng._language = lang
    monkeypatch.setattr(tts_engine, '_engine', eng)
    return eng


def _clips(text):
    """The clips the real pipeline hands its voice, fed the way HARTOS's
    _speak_by_sentence feeds it (speech_runs, flush, wait)."""
    clips = []

    def synth(chunk, scratch):
        clips.append(chunk)
        try:
            os.unlink(scratch)
        except OSError:
            pass
        return None

    pipe = SentencePipeline(synth)
    try:
        for run in speech_runs(text):
            pipe.feed(run)
        pipe.flush()
        pipe.wait()
    finally:
        pipe.shutdown()
    return clips


def _per_sentence(monkeypatch, text):
    """The clips with no engine at all: one per sentence, as before."""
    monkeypatch.setattr(tts_engine, '_engine', None)
    return _clips(text)


def _heard(clips, cost):
    """When each clip is ready and whether the listener waits for it, for a
    voice that makes clips one at a time at ``cost``: (first audio s, the
    longest silence between clips s)."""
    ready = play_end = 0.0
    first, longest_wait = None, 0.0
    for clip in clips:
        ready += cost['per_call_s'] + cost['per_char_s'] * len(clip)
        if first is None:
            first = ready
        else:
            longest_wait = max(longest_wait, ready - play_end)
        play_end = max(ready, play_end) + cost['audio_per_char_s'] * len(clip)
    return first, longest_wait


# ── Setup measures ──────────────────────────────────────────────────────

def test_setup_writes_each_languages_cost_for_the_device_it_spoke_on(monkeypatch):
    voice = tts_engine.BACKEND_INDIC_PARLER
    _set_up(monkeypatch, voice, 'cuda', {'ta': MMS, 'en': SLOW_GPU})
    on_file = _on_file()
    for lang, cost in (('ta', MMS), ('en', SLOW_GPU)):
        got = on_file[voice][lang]['cuda']
        # The audio is read back from WAV frames, so to a frame.
        for key, value in cost.items():
            assert got[key] == pytest.approx(value, rel=1e-4), (lang, key, got)


def test_setup_measures_with_lines_longer_than_its_greeting(monkeypatch):
    said = _set_up(monkeypatch, tts_engine.BACKEND_MMS_TTS, 'cpu', {'ta': MMS})
    greeting = tts_handshake._pick_greeting('ta')[1]
    lengths = sorted({len(text) for _lang, text in said})
    assert lengths[0] == len(greeting) and lengths[-1] > 2 * len(greeting), lengths


def test_a_voice_that_cannot_say_where_it_ran_is_not_put_on_file(monkeypatch):
    _set_up(monkeypatch, tts_engine.BACKEND_MMS_TTS, None, {'ta': MMS})
    assert not _on_file().get(tts_engine.BACKEND_MMS_TTS)


def test_a_voice_set_up_before_is_measured_once_and_silently(monkeypatch):
    """The boot warm-up's call: a voice with nothing on file runs setup's
    measure (no card, nothing played); with values on file it does not."""
    shown, played = [], []
    monkeypatch.setattr(tts_handshake, '_broadcast', shown.append)
    monkeypatch.setattr(tts_handshake, '_play_locally', played.append)
    voice = tts_engine.BACKEND_MMS_TTS
    clock = _Clock()
    monkeypatch.setattr(tts_handshake, 'time',
                        types.SimpleNamespace(monotonic=clock.monotonic))
    eng = TTSEngine.__new__(TTSEngine)
    eng._backends = {voice: _Loaded('cpu')}
    eng._active_backend = voice
    said = []

    def say(text, output_path, language=None, **_k):
        clock.now += MMS['per_call_s'] + MMS['per_char_s'] * len(text)
        said.append(text)
        return _wav(output_path, MMS['audio_per_char_s'] * len(text))

    monkeypatch.setattr(eng, 'synthesize', say)
    monkeypatch.setattr(eng, 'set_backend', lambda backend: True)
    monkeypatch.setattr(eng, 'verify_synth_via_backend',
                        lambda backend, text, path, language=None: say(text, path, language))

    assert eng.measure_voice_if_unmeasured(voice, 'ta') is True
    assert _on_file()[voice]['ta']['cpu']['per_call_s'] == pytest.approx(MMS['per_call_s'])
    assert not shown and not played, (shown, played)
    del said[:]
    tts_handshake.invalidate()
    assert eng.measure_voice_if_unmeasured(voice, 'ta') is False
    assert said == []


# ── The splitter reads what setup measured ──────────────────────────────

def test_rumis_reply_is_one_clip(monkeypatch):
    voice = tts_engine.BACKEND_MMS_TTS
    _set_up(monkeypatch, voice, 'cpu', {'ta': MMS})
    _speaking(monkeypatch, voice, 'ta', 'cpu')
    assert _clips(RUMI) == [RUMI]


@pytest.mark.parametrize('cost,device', [(MMS, 'cpu'), (SLOW_GPU, 'cuda')],
                         ids=['fast_cpu_voice', 'slow_gpu_voice'])
def test_a_long_reply_starts_sooner_than_one_call_and_never_waits(monkeypatch, cost, device):
    voice = tts_engine.BACKEND_KOKORO
    per_sentence = _per_sentence(monkeypatch, EINSTEIN)
    assert len(per_sentence) == 9
    _set_up(monkeypatch, voice, device, {'en': cost})
    _speaking(monkeypatch, voice, 'en', device)
    clips = _clips(EINSTEIN)
    assert ' '.join(clips).split() == EINSTEIN.split()
    first, longest_wait = _heard(clips, cost)
    whole, _ = _heard([EINSTEIN], cost)
    assert first < whole, (first, whole, clips[0])
    # Setup's audio figure is read to a WAV frame, so within a millisecond.
    assert longest_wait <= 1e-3, (longest_wait, [len(c) for c in clips])
    assert len(clips) <= len(per_sentence), [len(c) for c in clips]


def test_a_long_reply_on_a_fast_voice_is_cut_once(monkeypatch):
    """Warm mms_tts makes 9 s of audio in about 1.3 s: after a first clip
    that costs at most one call more than the first sentence alone, the
    rest is made, as one clip, long before the first one stops playing."""
    voice = tts_engine.BACKEND_MMS_TTS
    _set_up(monkeypatch, voice, 'cpu', {'en': MMS})
    _speaking(monkeypatch, voice, 'en', 'cpu')
    clips = _clips(EINSTEIN)
    assert len(clips) == 2, [len(c) for c in clips]


# ── Nothing measured: as before ─────────────────────────────────────────

def test_with_nothing_on_file_each_sentence_is_its_own_clip(monkeypatch):
    voice = tts_engine.BACKEND_MMS_TTS
    _speaking(monkeypatch, voice, 'ta', 'cpu')
    expected = ['ஐயோ, நான் ருமி!', 'உன்னைக் கேட்கிறேன்.', 'தாய்மாருடன் பேசுகிறேன்.',
                'மகிழ்ச்சியாக இருக்கிறேன்!']
    assert _clips(RUMI) == expected
    assert _per_sentence(monkeypatch, RUMI) == expected


def test_values_for_another_device_are_not_used(monkeypatch):
    voice = tts_engine.BACKEND_MMS_TTS
    _set_up(monkeypatch, voice, 'cuda', {'ta': MMS})
    _speaking(monkeypatch, voice, 'ta', 'cpu')
    assert len(_clips(RUMI)) == 4


# ── What is never lost or cut ───────────────────────────────────────────

def test_one_word_sentences_are_never_dropped(monkeypatch):
    voice = tts_engine.BACKEND_MMS_TTS
    _set_up(monkeypatch, voice, 'cpu', {'en': MMS})
    _speaking(monkeypatch, voice, 'en', 'cpu')
    text = 'Yes. I will come over after school. OK. Thank you for asking me. No'
    assert ' '.join(_clips(text)).split() == text.split()


def _parts(segments):
    other = [(s['type'], s.get('text', '').strip()) for s in segments
             if s.get('type', 'speech') != 'speech']
    words = {}
    for s in segments:
        if s.get('type', 'speech') == 'speech':
            words.setdefault(s.get('lang'), []).extend(s.get('text', '').split())
    return other, words


def test_a_sung_part_and_a_marked_language_stay_whole_and_apart(monkeypatch):
    text = ('Listen to this. <sing>Twinkle twinkle. Little star.</sing> '
            'Now in Spanish. <lang es>Hola amigo. ¿Cómo estás?</lang> Good.')
    sentences = _per_sentence(monkeypatch, text)
    voice = tts_engine.BACKEND_MMS_TTS
    _set_up(monkeypatch, voice, 'cpu', {'en': MMS})
    _speaking(monkeypatch, voice, 'en', 'cpu')
    clips = _clips(text)
    whole = _parts(segment(text, language='en'))
    assert _parts([s for clip in clips for s in segment(clip, language='en')]) == whole
    # A sentence holding a part another voice says is a clip of its own.
    tagged = [s for s in sentences if '<sing>' in s or '<lang' in s]
    assert tagged and all(s in clips for s in tagged), (tagged, clips)
