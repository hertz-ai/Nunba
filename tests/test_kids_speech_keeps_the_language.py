"""The kids speech routes hand the caller's language to the voice.

Review of 2f567da2 (F2): /api/social/tts/quick and /tts/submit read text,
voice and speed and dropped "language", so a Tamil flashcard was routed as
if no language had been named, while /tts/synthesize passed it on.  The kids
client already sends it on submit (kidsMediaApi.submitTTS).

No engine is loaded: synthesize_text is a stand-in that records what it was
asked and returns a small WAV made here.
"""
import os
import sys
import time
import wave

import pytest
from flask import Flask

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import routes.chatbot_routes as cr  # noqa: E402


@pytest.fixture
def asked(tmp_path, monkeypatch):
    calls = []

    def _speak(text, voice=None, speed=1.0, output_path=None, language=None):
        calls.append({'text': text, 'language': language})
        path = str(tmp_path / f'clip{len(calls)}.wav')
        with wave.open(path, 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b'\x01\x00' * 1600)
        return path

    monkeypatch.setattr(cr, 'TTS_AVAILABLE', True)
    monkeypatch.setattr(cr, 'synthesize_text', _speak, raising=False)
    return calls


@pytest.fixture
def client():
    app = Flask(__name__)
    app.route('/tts/quick', methods=['POST'])(cr.tts_kids_quick)
    app.route('/tts/submit', methods=['POST'])(cr.tts_kids_submit)
    with app.test_client() as c:
        yield c


def _wait_for_one(calls):
    deadline = time.time() + 5
    while not calls and time.time() < deadline:
        time.sleep(0.02)


def test_quick_passes_the_named_language(client, asked):
    r = client.post('/tts/quick', json={'text': 'பந்து', 'language': 'ta'})
    assert r.status_code == 200 and r.get_json()['success'] is True
    assert asked == [{'text': 'பந்து', 'language': 'ta'}]


def test_quick_without_a_language_names_none(client, asked):
    r = client.post('/tts/quick', json={'text': 'ball'})
    assert r.status_code == 200
    assert asked[0]['language'] is None


def test_quick_with_a_blank_language_names_none(client, asked):
    client.post('/tts/quick', json={'text': 'ball', 'language': ''})
    assert asked[0]['language'] is None


def test_submit_passes_the_named_language(client, asked):
    r = client.post('/tts/submit', json={'text': 'गेंद', 'language': 'hi'})
    assert r.get_json()['success'] is True
    _wait_for_one(asked)
    assert asked == [{'text': 'गेंद', 'language': 'hi'}]


# ── Review rv_tts2 of a9ff19f7 ────────────────────────────────────────

@pytest.mark.parametrize('not_a_language', [5, '   ', [], {'a': 1}, True])
def test_only_a_non_blank_string_names_a_language(client, asked, not_a_language):
    client.post('/tts/quick', json={'text': 'ball', 'language': not_a_language})
    assert asked[0]['language'] is None


def test_a_named_language_is_trimmed(client, asked):
    client.post('/tts/quick', json={'text': 'ball', 'language': ' hi '})
    assert asked[0]['language'] == 'hi'


@pytest.fixture
def piper(monkeypatch):
    """The engine gives nothing, so the quick route falls back to Piper."""
    import tts.piper_tts as pp
    said = []
    monkeypatch.setattr(cr, 'TTS_AVAILABLE', True)
    monkeypatch.setattr(cr, 'synthesize_text', lambda *a, **k: None,
                        raising=False)
    monkeypatch.setattr(pp, 'synthesize_text',
                        lambda text, voice_id=None, speed=1.0:
                        said.append(voice_id) or None)
    return said


def test_the_piper_fallback_speaks_in_the_named_languages_voice(client, piper):
    import tts.piper_tts as pp
    client.post('/tts/quick', json={'text': 'गेंद', 'language': 'hi'})
    assert piper == [pp.voice_for_lang('hi')]


def test_the_piper_fallback_is_not_used_where_piper_has_no_voice(client, piper):
    """Tamil: Piper ships no voice, so the card is told to try again instead
    of hearing Tamil words in an English voice."""
    r = client.post('/tts/quick', json={'text': 'பந்து', 'language': 'ta'})
    assert piper == []
    assert r.status_code == 202 and r.get_json()['success'] is False


def test_the_piper_fallback_without_a_language_is_as_before(client, piper):
    client.post('/tts/quick', json={'text': 'ball'})
    assert piper == [None]
