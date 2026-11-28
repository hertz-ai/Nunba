"""When no voice can speak a language, the speak route says why.

Live 28 Nov 2026: a Japanese line answered 500 {"error": "Synthesis failed"}
while the log held the whole reason (one voice demoted after a failed
install, three left out for GPU memory).  A caller could not tell "no voice
right now" from a server fault, and could not show the person anything.

Nothing here loads an engine or reads the real voice record: the engine is a
stand-in holding the two methods the route's reason comes from.
"""
import os
import sys

import pytest
from flask import Flask

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from integrations.channels.media import tts_text_normalizer as tn  # noqa: E402

import routes.chatbot_routes as cr  # noqa: E402
import tts.tts_engine as te  # noqa: E402


class _EngineThatKnows:
    def __init__(self, set_aside):
        self._known = set_aside
        self.asked = []

    def _set_aside_for(self, language):
        self.asked.append(language)
        return list(self._known)

    _say_set_aside = staticmethod(te.TTSEngine._say_set_aside)


@pytest.fixture(autouse=True)
def _no_model_no_audio(tmp_path, monkeypatch):
    monkeypatch.setenv('HEVOLVE_CACHE_DIR', str(tmp_path / 'norm'))
    monkeypatch.setattr(tn, '_llm_normalize', lambda *a, **k: None)
    monkeypatch.setattr(cr, 'TTS_AVAILABLE', True)
    monkeypatch.setattr(cr, 'synthesize_text',
                        lambda *a, **k: None, raising=False)


@pytest.fixture
def client():
    app = Flask(__name__)
    app.route('/tts/synthesize', methods=['POST'])(cr.tts_synthesize)
    with app.test_client() as c:
        yield c


_JAPANESE = [
    {'backend': 'cosyvoice3', 'why': 'vram', 'free_gb': 1.0, 'needed_gb': 4.0},
    {'backend': 'melotts', 'why': 'demoted', 'failures': 1},
]


def test_voices_set_aside_answer_no_voice_available_with_the_reason(
        client, monkeypatch):
    engine = _EngineThatKnows(_JAPANESE)
    monkeypatch.setattr(te, '_engine', engine)
    resp = client.post('/tts/synthesize',
                       json={'text': 'こんにちは', 'language': 'ja'})
    assert resp.status_code == 503
    body = resp.get_json()
    assert body['error'] == 'No voice available'
    assert body['language'] == 'ja'
    assert body['set_aside'] == _JAPANESE
    assert 'cosyvoice3 skipped for VRAM (1.0 GB free, 4.0 GB needed)' in body['reason']
    assert 'melotts demoted' in body['reason']
    assert body['spoken_text'] == 'こんにちは'
    assert engine.asked == ['ja']


def test_a_voice_that_failed_on_this_line_is_a_fault_not_no_voice(
        client, monkeypatch):
    tried = [{'backend': 'piper', 'why': 'failed_on_this_line',
              'failures_in_a_row': 1, 'demoted': False},
             {'backend': 'melotts', 'why': 'demoted', 'failures': 1}]
    monkeypatch.setattr(te, '_engine', _EngineThatKnows(tried))
    resp = client.post('/tts/synthesize',
                       json={'text': 'Hello', 'language': 'en'})
    assert resp.status_code == 500
    assert resp.get_json() == {'error': 'Synthesis failed',
                               'spoken_text': 'Hello'}


def test_nothing_set_aside_is_still_a_synthesis_failure(client, monkeypatch):
    monkeypatch.setattr(te, '_engine', _EngineThatKnows([]))
    resp = client.post('/tts/synthesize',
                       json={'text': 'Hello', 'language': 'en'})
    assert resp.status_code == 500
    assert resp.get_json() == {'error': 'Synthesis failed',
                               'spoken_text': 'Hello'}


def test_asking_why_makes_no_engine(client, monkeypatch):
    monkeypatch.setattr(te, '_engine', None)
    made = []
    monkeypatch.setattr(te, 'TTSEngine',
                        lambda *a, **k: made.append(1) or object())
    resp = client.post('/tts/synthesize',
                       json={'text': 'Hello', 'language': 'en'})
    assert resp.status_code == 500
    assert made == []
    assert te.why_no_voice('ja') == ([], '')


def test_a_reason_that_cannot_be_read_does_not_hide_the_failure(
        client, monkeypatch):
    class _Broken:
        def _set_aside_for(self, language):
            raise RuntimeError('state lock gone')
    monkeypatch.setattr(te, '_engine', _Broken())
    resp = client.post('/tts/synthesize',
                       json={'text': 'Hello', 'language': 'en'})
    assert resp.status_code == 500
    assert resp.get_json()['error'] == 'Synthesis failed'


@pytest.mark.parametrize('language', ['sr', 'ks', 'si'])
def test_a_language_no_voice_here_speaks_is_no_voice_available(
        client, monkeypatch, language):
    """Serbian, Kashmiri and Sinhala have an empty capable row: nothing is
    set aside for them, and the route answered 500 "Synthesis failed"."""
    monkeypatch.setattr(te, '_engine', _EngineThatKnows([]))
    r = client.post('/tts/synthesize',
                    json={'text': 'a line', 'language': language})
    assert r.status_code == 503
    body = r.get_json()
    assert body['error'] == 'No voice available'
    assert body['language'] == language and language in body['reason']
    assert body['set_aside'] == []


def test_a_language_with_voices_and_nothing_set_aside_stays_a_fault(
        client, monkeypatch):
    monkeypatch.setattr(te, '_engine', _EngineThatKnows([]))
    r = client.post('/tts/synthesize', json={'text': 'a line', 'language': 'ta'})
    assert r.status_code == 500
    assert r.get_json()['error'] == 'Synthesis failed'


# ── Review rv_stt3 of d42b1a2e: the speak route checks the language too ──

@pytest.mark.parametrize('sent, heard', [
    (5, None), (True, None), ('   ', None), ('', None), (' hi ', 'hi'),
    ('ta', 'ta')])
def test_the_speak_route_takes_only_a_named_language(
        client, monkeypatch, sent, heard):
    """A number reached the engine as a language and answered 500; a blank
    reached it unchanged.  Only a non-blank string names a language, as on
    the kids routes."""
    got = []
    monkeypatch.setattr(
        cr, 'synthesize_text',
        lambda *a, **k: got.append(k.get('language')) or None, raising=False)
    r = client.post('/tts/synthesize', json={'text': 'ball', 'language': sent})
    assert got == [heard]
    assert r.status_code != 200          # the stand-in engine gave no audio
