"""A sung part that no singer can make is spoken, never dropped.

Owner, 28 Nov 2026, singing part 3 of 4 ("all 4 parts").  A reply's
<sing>...</sing> (or <lyrics>) words go to a singing model through
_synth_sing_segment.  On a machine where nothing can sing (no singing model
installed, the composer is down, it failed or timed out) that call returns
nothing, and _synthesize_multilingual dropped the part: a reply that was all
<sing> played nothing at all, and a rhyme between two spoken lines lost its
words.  Now the words are spoken instead, in the language the segmenter
detects for them (a Tamil rhyme is spoken by the Tamil voice, not by
English), and the rest of the line is unchanged.  A <music> part has no words
to speak and is still left out when it cannot be made.

Real TTSEngine._synthesize_multilingual, the real language segmenter and the
real WAV join.  The speaking and singing engines are stand-ins that write a
tone in a real engine's format; nothing else is stubbed.

    python -m pytest tests/test_a_sung_part_that_cannot_be_sung_is_spoken.py -q
"""
import math
import os
import sys
import wave

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import pytest  # noqa: E402

RATE = 22050


def _tone(path, seconds, rate=RATE):
    n = int(round(rate * seconds))
    frames = b''.join(
        int(0.25 * math.sin(2 * math.pi * 220 * i / rate) * 32767).to_bytes(
            2, 'little', signed=True) for i in range(n))
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return path


def _seconds(path):
    with wave.open(path, 'rb') as w:
        return w.getnframes() / w.getframerate()


@pytest.fixture
def engine(monkeypatch, tmp_path):
    """spoken: (text, lang) of every part the speaking engine was asked for.
    sung: the words the singer was asked for.  singer: what the singer does."""
    monkeypatch.setenv('NUNBA_TTS_STATE_PATH', str(tmp_path / 'tts_state.json'))
    from tts.tts_engine import TTSEngine
    eng = TTSEngine.__new__(TTSEngine)
    eng.spoken, eng.sung = [], []
    eng.singer = 'none'   # 'none' -> returns None, 'raise', 'empty' -> 0-byte file, 'sings'

    def speak(text, lang, out_path, *, warm_up=False, **_k):
        eng.spoken.append((text, lang))
        return _tone(out_path, 0.5)

    def sing(text, _duration, out_path):
        eng.sung.append(text)
        if eng.singer == 'raise':
            raise RuntimeError('composer is down')
        if eng.singer == 'empty':
            open(out_path, 'wb').close()
            return out_path
        if eng.singer == 'sings':
            return _tone(out_path, 1.5)
        return None

    eng._synth_speech_segment = speak
    eng._synth_sing_segment = sing
    eng._synth_music_segment = lambda *a, **k: None
    return eng


def _say(eng, text, tmp_path, language=None):
    """As TTSEngine.synthesize splits a reply: by the segmenter, with the
    requested language."""
    from tts.language_segmenter import segment
    return eng._synthesize_multilingual(segment(text, language=language),
                                        output_path=str(tmp_path / 'line.wav'))


def test_spanish_words_that_cannot_be_sung_are_spoken_in_spanish(engine, tmp_path):
    """Design review 1, item 1 (28 Nov): the unsung words were split with no
    language, so Latin-script words went to the English voice."""
    _say(engine, 'Escucha. <sing>la cucaracha ya no puede caminar</sing>', tmp_path,
         language='es')
    assert engine.spoken == [('Escucha.', 'es'), ('la cucaracha ya no puede caminar', 'es')]


def test_a_reply_that_is_all_singing_is_spoken_in_the_engines_language(engine, tmp_path):
    engine._language = 'es'
    _say(engine, '<sing>la cucaracha</sing>', tmp_path, language='es')
    assert engine.spoken == [('la cucaracha', 'es')]


def test_an_all_singing_reply_asked_in_spanish_is_spoken_in_spanish_by_an_english_engine(
        engine, tmp_path):
    """Review of 1b55bfd2: the language synthesize() was asked for reaches the
    unsung words even when the engine's own language is another."""
    from tts.language_segmenter import segment
    engine._language = 'en'
    engine._synthesize_multilingual(segment('<sing>la cucaracha</sing>', language='es'),
                                    output_path=str(tmp_path / 'line.wav'), language='es')
    assert engine.spoken == [('la cucaracha', 'es')]


@pytest.mark.parametrize('singer', ['none', 'raise', 'empty'])
def test_a_reply_that_is_all_singing_is_spoken_when_nothing_can_sing(engine, tmp_path, singer):
    engine.singer = singer
    out = _say(engine, '<sing duration="15">Twinkle twinkle little star</sing>', tmp_path)
    assert engine.sung == ['Twinkle twinkle little star'], 'the singer is still asked first'
    assert [t for t, _ in engine.spoken] == ['Twinkle twinkle little star']
    assert out and os.path.isfile(out), 'the reply plays something'
    assert _seconds(out) == pytest.approx(0.5, abs=0.01)


def test_a_rhyme_between_spoken_lines_keeps_its_words_and_its_place(engine, tmp_path):
    out = _say(engine, 'Here is a rhyme. <sing>Row row row your boat</sing> Did you like it?',
               tmp_path)
    assert [t.strip() for t, _ in engine.spoken] == [
        'Here is a rhyme.', 'Row row row your boat', 'Did you like it?']
    assert _seconds(out) == pytest.approx(1.5, abs=0.02)


def test_lyrics_that_cannot_be_sung_are_spoken_too(engine, tmp_path):
    _say(engine, '<lyrics>Baa baa black sheep</lyrics>', tmp_path)
    assert engine.sung == ['Baa baa black sheep']
    assert [t for t, _ in engine.spoken] == ['Baa baa black sheep']


def test_a_tamil_rhyme_is_spoken_in_tamil(engine, tmp_path):
    _say(engine, '<sing>நிலா நிலா ஓடி வா</sing>', tmp_path)
    assert engine.spoken == [('நிலா நிலா ஓடி வா', 'ta')]


def test_a_sung_part_that_is_sung_is_not_also_spoken(engine, tmp_path):
    engine.singer = 'sings'
    out = _say(engine, 'Listen. <sing>Twinkle twinkle</sing>', tmp_path)
    assert [t.strip() for t, _ in engine.spoken] == ['Listen.']
    assert _seconds(out) == pytest.approx(0.5 + 1.5, abs=0.02)


def test_music_that_cannot_be_made_is_still_left_out(engine, tmp_path):
    out = _say(engine, 'Hello there. <music genre="jazz" duration="10">calm</music>', tmp_path)
    assert [t.strip() for t, _ in engine.spoken] == ['Hello there.']
    assert _seconds(out) == pytest.approx(0.5, abs=0.01)


# -- a singer slower than real time is not waited for ----------------------
#
# Live 2026-12-18, installed build, user 10202 agent 361, 12:42-12:49 IST.  The
# singer ran on the CPU and never finished a part.  One sung sentence held the
# one speech worker 219 s (99 s for the submit, then this loop's fixed 120 s)
# and the next replies started 90, 160, 164 and 44 s late.  The wait now comes
# from the part itself: no longer than it takes to play (its duration over
# HARTOS's LIVE_RTF, the speed a live session needs).
#
# The real _synth_media_segment, with HARTOS's media_agent stood in at the
# module boundary in the shapes the real one answers with, and a clock that
# moves only when the loop sleeps.

POLL_STEP_S = 2  # the loop's own sleep between polls; the wait may end one step past the bound


class _Singer:
    """media_agent as _synth_media_segment sees it.  The submit is queued (the
    real 'pending' answer); each poll answers 'processing' until ``done_after``
    polls, then the real 'completed' answer: the song kept in the singer's
    folder ``kept_dir`` (composer_output_dir()), named by the node's relative
    url for it and the kept file's path (media_agent._keep_composition).
    ``loading_s``: the first job after a singer start.  AceStep loads its models
    on its own event loop and answers no status read until then, so a read
    waits until the load ends or its own timeout does, and a read that times
    out answers in the real one's shape for it (media_agent's except branch)."""

    def __init__(self, monkeypatch, done_after=None, loading_s=0, kept_dir=None):
        import json
        import sys
        import time
        import types
        from pathlib import Path
        self.polls, self.done_after = 0, done_after
        self.now = [1_000_000.0]
        self.loaded_at = self.now[0] + loading_s
        # Where the finished song is kept and answered; a test may point it elsewhere.
        self.kept_dir = kept_dir
        self.song_at = os.path.join(kept_dir, 'song.wav') if kept_dir else None
        monkeypatch.setattr(time, 'time', lambda: self.now[0])
        monkeypatch.setattr(time, 'sleep', self._sleep)
        mod = types.ModuleType('integrations.service_tools.media_agent')
        mod.composer_output_dir = lambda: Path(self.kept_dir)
        mod.MEDIA_FAILED_STATUSES = frozenset({'failed', 'error'})
        mod.generate_media = lambda **_kw: json.dumps({
            'status': 'pending', 'output_modality': 'audio_music',
            'task_id': 'acestep_t1', 'poll_tool': 'check_media_status',
            'message': 'Music generation started.', 'model_used': 'acestep'})
        # The agent's tool takes only the task id and reads with its own 30 s.
        mod.check_media_status = lambda task_id: self._poll(task_id)
        mod.read_media_status = self._poll
        monkeypatch.setitem(sys.modules, 'integrations.service_tools.media_agent', mod)
        # No GPU is asked anything (the segment's compute note reads it).
        from integrations.service_tools.vram_manager import vram_manager
        monkeypatch.setattr(vram_manager, 'detect_gpu',
                            lambda *a, **k: {'free_gb': 0.0, 'cuda_available': False})
        # A url is fetched by the real requests, which cannot fetch the node-relative
        # url the real singer answers ("No scheme supplied", rv_sing2 P1).
        import requests
        real_get, self.fetched = requests.get, []

        def _get(url, *a, **kw):
            self.fetched.append(url)
            return real_get(url, *a, **kw)
        monkeypatch.setattr(requests, 'get', _get)
        self._json = json

    def _sleep(self, seconds=0, *_a, **_k):
        self.now[0] += seconds

    def waited(self):
        return self.now[0] - 1_000_000.0

    def _poll(self, task_id, timeout=30):
        # The real read never waits longer than its own limit, whatever time the caller has
        # (media_agent.STATUS_READ_TIMEOUT_S, rv_sing2 R1).
        timeout = min(timeout, 30)
        self.polls += 1
        self.now[0] += min(max(self.loaded_at - self.now[0], 0), timeout)
        if self.now[0] < self.loaded_at:
            return self._json.dumps({
                'status': 'error', 'unreachable': True,
                'error': "HTTPConnectionPool(host='127.0.0.1', port=1): Read timed out. "
                         f"(read timeout={timeout})"})
        if self.done_after is not None and self.polls >= self.done_after:
            # media_agent._keep_composition: the song is copied into composer_output_dir()
            # and answered as '/api/voice/audio/<name>' with the kept file's path.
            os.makedirs(os.path.dirname(self.song_at), exist_ok=True)
            _tone(self.song_at, 1.5)
            return self._json.dumps({
                'task_id': task_id, 'status': 'completed', 'progress': 100,
                'results': [{'type': 'audio',
                             'url': f'/api/voice/audio/{os.path.basename(self.song_at)}',
                             'path': self.song_at}]})
        return self._json.dumps({'task_id': task_id, 'status': 'processing', 'progress': 0})


def _live_rtf():
    from integrations.service_tools.vram_manager import LIVE_RTF
    return LIVE_RTF


@pytest.mark.parametrize('duration', [10, 20, 30])
def test_a_part_is_waited_for_no_longer_than_it_takes_to_play(monkeypatch, tmp_path, duration):
    singer = _Singer(monkeypatch)
    from tts.tts_engine import TTSEngine
    out = TTSEngine._synth_media_segment(
        None, 'audio_music', 'Singing: la la la', str(tmp_path / 'seg.wav'), duration=duration)
    assert out is None, 'nothing was sung'
    assert singer.polls >= 1, 'the singer is still asked how it is doing'
    assert singer.waited() <= duration / _live_rtf() + POLL_STEP_S, (
        f"a {duration} s part held the speech worker {singer.waited():.0f} s: a singer slower "
        f"than real time is not waited for")


def test_a_slow_singers_words_are_spoken_once_and_soon(engine, monkeypatch, tmp_path):
    """Through the reply's own path: the real sing segment over the slow singer,
    then the words, once (owner 28 Nov: never dropped)."""
    singer = _Singer(monkeypatch)
    del engine._synth_sing_segment  # the real one, over the real _synth_media_segment
    out = _say(engine, 'Listen. <sing duration="15">Twinkle twinkle little star</sing>', tmp_path)
    assert [t.strip() for t, _ in engine.spoken] == ['Listen.', 'Twinkle twinkle little star']
    assert out and os.path.isfile(out)
    assert singer.waited() <= 15 / _live_rtf() + POLL_STEP_S, (
        f"the sung part held the reply {singer.waited():.0f} s")


def test_a_singer_loading_its_models_holds_a_part_no_longer_than_it_takes_to_play(
        engine, monkeypatch, tmp_path):
    """rv_sing F1.  The first job after a singer start is queued at once, then AceStep loads its
    models and answers no status read for minutes, so each read waited its own 30 s past the
    part's deadline.  Probe: a 15 s part held the speech worker 32 s.  Live on build #56: a job
    accepted at 08:40:01.675 had its words spoken at 08:40:38.243."""
    singer = _Singer(monkeypatch, loading_s=300)
    del engine._synth_sing_segment
    out = _say(engine, 'Listen. <sing duration="15">Twinkle twinkle little star</sing>', tmp_path)
    assert singer.waited() <= 15 / _live_rtf() + POLL_STEP_S, (
        f"a singer loading its models held a 15 s part {singer.waited():.0f} s")
    assert [t.strip() for t, _ in engine.spoken] == ['Listen.', 'Twinkle twinkle little star'], (
        'the words are spoken, once')
    assert out and os.path.isfile(out)


def test_a_long_part_on_a_loading_singer_holds_no_longer_than_one_read(
        engine, monkeypatch, tmp_path):
    """rv_sing2 R1.  A part longer than one status read (the tag's cap is 120 s): before F1 its
    first read on a loading singer gave up at 30 s and the part ended at 32 s; F1 handed that
    read all 120 s and the reply waited 122.4 s.  A read stays a read: the part ends at its
    first failed read, as it did."""
    singer = _Singer(monkeypatch, loading_s=600)
    del engine._synth_sing_segment
    out = _say(engine, 'Listen. <sing duration="120">Twinkle twinkle little star</sing>', tmp_path)
    assert singer.waited() <= 30 + POLL_STEP_S, (
        f"a singer loading its models held a 120 s part {singer.waited():.0f} s")
    assert [t.strip() for t, _ in engine.spoken] == ['Listen.', 'Twinkle twinkle little star'], (
        'the words are spoken, once')
    assert out and os.path.isfile(out)


@pytest.mark.parametrize('done_after', [3, 8])
def test_a_singer_that_keeps_up_still_sings(engine, monkeypatch, tmp_path, done_after):
    """The other side: a part made inside the time it takes to play is sung, not spoken.  Poll 8
    of a 15 s part is the loop's last look, one step past its deadline: it counts when the singer
    answers within the time that was left before that look's 2 s sleep (here at once).
    rv_sing2 P1: the singer answers a finished song as the node's relative url beside the kept
    file; the url's GET raised "No scheme supplied", so every song made in time was spoken."""
    singer = _Singer(monkeypatch, done_after=done_after, kept_dir=str(tmp_path / 'output'))
    del engine._synth_sing_segment
    out = _say(engine, 'Listen. <sing duration="15">Twinkle twinkle little star</sing>', tmp_path)
    assert [t.strip() for t, _ in engine.spoken] == ['Listen.']
    assert singer.polls == done_after
    assert _seconds(out) == pytest.approx(0.5 + 1.5, abs=0.02)
    assert singer.fetched == [], 'the song kept on this node is taken from it, not over HTTP'


def test_a_song_answered_outside_the_singers_folder_is_not_taken(engine, monkeypatch, tmp_path):
    """rv_sing2 P1's limit: a status answer names a file, and only a file inside the folder the
    singer keeps its songs in (composer_output_dir) is opened.  Here the answer climbs out of
    that folder with '..' to a file that is there: it is not taken, and the words are spoken."""
    singer = _Singer(monkeypatch, done_after=3, kept_dir=str(tmp_path / 'output'))
    singer.song_at = os.path.join(singer.kept_dir, '..', 'elsewhere.wav')
    del engine._synth_sing_segment
    out = _say(engine, 'Listen. <sing duration="15">Twinkle twinkle little star</sing>', tmp_path)
    assert os.path.isfile(tmp_path / 'elsewhere.wav'), 'the file was there to be taken'
    assert [t.strip() for t, _ in engine.spoken] == ['Listen.', 'Twinkle twinkle little star']
    assert _seconds(out) == pytest.approx(0.5 + 0.5, abs=0.02)
