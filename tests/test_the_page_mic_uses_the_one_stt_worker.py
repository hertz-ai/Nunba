"""One Whisper for the page's mic: /voice/transcribe uses the STT worker.

The route used to decode in the app's own process first and always, and
only fell to the worker when that returned nothing.  Every other caller
uses the worker, so on Windows the GPU held two 'small' models (measured
2026-11-29: 795 MiB in Nunba.exe, 795 MiB in the worker), and a mic turn
from the page skipped the worker's post-filter and its audit-trail line.

The route keeps no decoder of its own.  Where a build's worker cannot start
(cx_Freeze on macOS), whisper_transcribe itself decodes in the app's process:
HARTOS's rule, at the one STT entry.  And a decode that failed is answered as
a failure: 713d4658 answered 200 {"success": true} with no text for a crashed
worker, a timeout and a held-back start alike (review rv_stt1, R5b).

Which caller this is: nothing in landing-page/src calls /voice/transcribe
(the page's mic streams to /voice/stt/stream-port, phones call HARTOS's
/api/voice/transcribe).  It is the file-upload transcribe route, and the
second Whisper it loaded was seen under bench clients.
"""
import io
import json
import os
import sys
import types
import wave

import pytest
from flask import Flask

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import routes.chatbot_routes as cr  # noqa: E402

pytestmark = pytest.mark.timeout(30)


def _wav():
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b'\x00\x00' * 1600)
    return buf.getvalue()


@pytest.fixture
def stt(monkeypatch):
    """The route with both decoders stood in for: what the worker answers
    is the test's to set; returns the calls each one got."""
    monkeypatch.delenv('NUNBA_CI', raising=False)
    import core.platform.events as events
    import integrations.service_tools.whisper_tool as whisper_tool
    calls = {'worker': [], 'here': [], 'worker_says': None, 'here_says': None}

    def _worker(path, language=None):
        calls['worker'].append(language)
        return json.dumps(calls['worker_says'])

    def _here(path, language=None):
        calls['here'].append(language)
        if isinstance(calls['here_says'], Exception):
            raise calls['here_says']
        return calls['here_says'] and json.dumps(calls['here_says'])
    monkeypatch.setattr(whisper_tool, 'whisper_transcribe', _worker)
    monkeypatch.setattr(whisper_tool, '_faster_whisper_transcribe', _here)
    monkeypatch.setattr(events, 'emit_event', lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, 'hart_intelligence', types.SimpleNamespace(
        _evaluate_audio_watchers=lambda uid, text: None))

    def _no_catalog():
        raise RuntimeError('no model catalog in this test')
    monkeypatch.setitem(sys.modules, 'models.orchestrator',
                        types.SimpleNamespace(get_orchestrator=_no_catalog))
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.route('/voice/transcribe', methods=['POST'])(cr.voice_transcribe)
    calls['client'] = app.test_client()
    return calls


def _say(stt, **fields):
    return stt['client'].post(
        '/voice/transcribe',
        data={'audio': (io.BytesIO(_wav()), 'mic.wav'), **fields},
        content_type='multipart/form-data',
        environ_base={'REMOTE_ADDR': '127.0.0.1'})


def test_a_clip_is_decoded_by_the_worker_and_nowhere_else(stt):
    stt['worker_says'] = {'text': 'say ball', 'language': 'en'}
    stt['here_says'] = {'text': 'a second copy decoded this', 'language': 'en'}
    resp = _say(stt)
    assert resp.status_code == 200
    assert resp.get_json() == {'success': True, 'text': 'say ball', 'language': 'en'}
    assert len(stt['worker']) == 1
    assert stt['here'] == [], 'a second Whisper was loaded in the app process'


def test_a_clip_with_no_speech_is_a_success_with_no_text(stt):
    stt['worker_says'] = {'text': '', 'language': 'unknown'}
    resp = _say(stt)
    assert resp.status_code == 200
    assert resp.get_json()['success'] is True and resp.get_json()['text'] == ''
    assert stt['here'] == []


def test_a_declared_language_reaches_the_worker(stt):
    stt['worker_says'] = {'text': 'vanakkam', 'language': 'ta'}
    _say(stt, preferred_lang='ta')
    assert stt['worker'] == ['ta'] and stt['here'] == []


def test_english_as_the_stored_default_is_not_forced_on_the_decode(stt):
    stt['worker_says'] = {'text': 'vanakkam', 'language': 'ta'}
    _say(stt, preferred_lang='en')
    assert stt['worker'] == [None]


@pytest.mark.parametrize('answer', [
    {'error': 'whisper crashed: died mid-request', 'transient': True},
    {'error': 'whisper worker error: bad request'},
    {'error': 'No STT engine available'},
    {'error': 'whisper is held back after a failed start', 'transient': True,
     'held_back': True, 'start_failed': True, 'retry_at': 1795950000.0,
     'cause': 'OSError: [Errno 28] No space left on device'},
    {'error': 'STT worker cannot start (exited 0) and the decode in this '
              'process failed: boom', 'cause': 'exited 0', 'start_failed': True},
])
def test_a_decode_that_failed_is_answered_as_a_failure(stt, answer):
    stt['worker_says'] = answer
    stt['here_says'] = {'text': 'decoded inside the app', 'language': 'en'}
    resp = _say(stt)
    body = resp.get_json()
    assert resp.status_code == 503
    assert body['success'] is False and body['error'] == answer['error']
    assert 'text' not in body
    for field in ('cause', 'transient', 'held_back', 'retry_at'):
        assert body.get(field) == answer.get(field), field
    assert stt['here'] == [], 'what killed the worker would run inside the app'


def test_the_route_tells_the_catalog_nothing_about_which_model_loaded(stt, monkeypatch):
    # It reported "Whisper Base, cpu" after every call, whatever had loaded.
    told = []
    monkeypatch.setitem(
        sys.modules, 'models.orchestrator', types.SimpleNamespace(
            get_orchestrator=lambda: types.SimpleNamespace(
                notify_loaded=lambda *a, **k: told.append((a, k)))))
    stt['worker_says'] = {'text': 'say ball', 'language': 'en'}
    assert _say(stt).status_code == 200
    assert told == []
