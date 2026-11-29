"""One Whisper for the page's mic: /voice/transcribe uses the STT worker.

The route used to decode in the app's own process first and always, and
only fell to the worker when that returned nothing.  Every other caller
uses the worker, so on Windows the GPU held two 'small' models (measured
2026-11-29: 795 MiB in Nunba.exe, 795 MiB in the worker), and a mic turn
from the page skipped the worker's post-filter and its audit-trail line.

The decode in this process stays for the build whose worker cannot start
(cx_Freeze on macOS), and only then.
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


def test_a_mic_turn_is_decoded_by_the_worker_and_nowhere_else(stt):
    stt['worker_says'] = {'text': 'say ball', 'language': 'en'}
    stt['here_says'] = {'text': 'a second copy decoded this', 'language': 'en'}
    resp = _say(stt)
    assert resp.status_code == 200
    assert resp.get_json()['text'] == 'say ball'
    assert len(stt['worker']) == 1
    assert stt['here'] == [], 'a second Whisper was loaded in the app process'


def test_a_clip_with_no_speech_is_not_decoded_a_second_time(stt):
    # The worker's '' is its answer (no speech): the old route read an
    # empty in-process answer as "try the other one".
    stt['worker_says'] = {'text': '', 'language': 'en'}
    stt['here_says'] = {'text': 'thank you for watching', 'language': 'en'}
    resp = _say(stt)
    assert resp.get_json().get('text') == ''
    assert stt['here'] == []


def test_a_declared_language_reaches_the_worker(stt):
    stt['worker_says'] = {'text': 'vanakkam', 'language': 'ta'}
    _say(stt, preferred_lang='ta')
    assert stt['worker'] == ['ta'] and stt['here'] == []


@pytest.mark.parametrize('answer', [
    {'error': 'whisper worker startup failed: exited with code 0',
     'cause': '', 'start_failed': True},
    {'error': 'whisper is held back after a failed start', 'transient': True,
     'held_back': True, 'start_failed': True},
])
def test_a_worker_that_cannot_start_leaves_the_decode_to_this_process(stt, answer):
    stt['worker_says'] = answer
    stt['here_says'] = {'text': 'say ball', 'language': 'en'}
    resp = _say(stt, preferred_lang='ta')
    assert resp.status_code == 200
    assert resp.get_json()['text'] == 'say ball'
    assert stt['here'] == ['ta'], 'one decode here, with the same language'
    assert len(stt['worker']) == 1


@pytest.mark.parametrize('answer', [
    {'error': 'whisper crashed: died mid-request', 'transient': True},
    {'error': 'whisper worker error: bad request'},
    {'error': 'Transcription failed: unreadable audio'},
])
def test_a_worker_that_started_and_failed_is_not_retried_in_the_app(stt, answer):
    stt['worker_says'] = answer
    stt['here_says'] = {'text': 'decoded inside the app', 'language': 'en'}
    resp = _say(stt)
    assert stt['here'] == [], 'what killed the worker would run inside the app'
    assert 'decoded inside the app' not in resp.get_data(as_text=True)


def test_no_worker_and_a_failing_decode_here_answers_the_workers_error(stt):
    stt['worker_says'] = {'error': 'whisper worker startup failed: boom',
                          'start_failed': True}
    stt['here_says'] = RuntimeError('no faster_whisper in this build')
    resp = _say(stt)
    assert stt['here'] == [None]
    assert resp.status_code < 500 or 'boom' in resp.get_data(as_text=True)
