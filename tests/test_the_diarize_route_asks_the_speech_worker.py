"""POST /voice/diarize counts the voices of a clip with the speech worker
(HARTOS speaker_turns.speaker_count), not the pyannote sidecar's socket.

HARTOS C3 (12-02): Nemotron's offline call on the speaker-turns worker says
who spoke when, the same worker the open mic's speech gate uses (gate 2: a
30 s clip in 0.03 s on NVIDIA, 0.37 s on the iGPU, 0.6 s on the CPU).  The
pyannote sidecar this route proxied to needs whisperx, which the installed
app does not ship, so the route answered 503 on every install (gate 1,
sidecar_list.md).  The answer keeps its fields: no_of_speaker, stop_mic, and
the perception.audio.speaker event.

    python -m pytest tests/test_the_diarize_route_asks_the_speech_worker.py -q
"""
import io
import os
import sys
import wave

import pytest
from flask import Flask

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import routes.chatbot_routes as cr  # noqa: E402

pytestmark = pytest.mark.timeout(30)


def _wav(seconds, rate=16000, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b'\x00\x10' * int(seconds * rate) * channels)
    return buf.getvalue()


@pytest.fixture
def route(monkeypatch):
    """The route on a bare app; the speech worker's count stood in for, and
    any socket to the sidecar refused."""
    from integrations.audio import speaker_turns
    import core.platform.events as events
    seen = {'counted': [], 'events': []}
    answer = {'count': 2}

    def _count(pcm):
        seen['counted'].append(len(pcm))
        return answer['count']
    monkeypatch.setattr(speaker_turns, 'speaker_count', _count, raising=False)
    monkeypatch.setattr(events, 'emit_event',
                        lambda topic, data, *a, **k: seen['events'].append((topic, data)))

    def _no_socket(*a, **k):
        raise AssertionError('the pyannote sidecar was asked')
    import websockets
    monkeypatch.setattr(websockets, 'connect', _no_socket, raising=False)
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.route('/voice/diarize', methods=['POST'])(cr.voice_diarize)
    return app.test_client(), seen, answer


def _post(client, body):
    return client.post('/voice/diarize', content_type='multipart/form-data',
                       data={'audio': (io.BytesIO(body), 'clip.wav'), 'user_id': 'u1'},
                       environ_base={'REMOTE_ADDR': '127.0.0.1'})


def test_two_voices_are_counted_by_the_speech_worker(route):
    """RED at 5068a1ea: the route asked the sidecar's socket."""
    client, seen, _answer = route
    resp = _post(client, _wav(2.0))
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json() == {'success': True, 'no_of_speaker': 2, 'stop_mic': True}
    assert seen['counted'] == [2 * 2 * 16000]
    assert seen['events'] == [('perception.audio.speaker',
                               {'user_id': 'u1', 'speaker_count': 2, 'stop_mic': True})]


def test_one_voice_does_not_stop_the_mic(route):
    client, _seen, answer = route
    answer['count'] = 1
    assert _post(client, _wav(1.0)).get_json() == {
        'success': True, 'no_of_speaker': 1, 'stop_mic': False}


def test_another_rate_is_heard_at_16_khz(route):
    client, seen, _answer = route
    assert _post(client, _wav(1.0, rate=48000)).status_code == 200
    assert seen['counted'] == [1 * 2 * 16000]


def test_a_stereo_clip_is_counted_as_one_mono_channel(route):
    """rv_c3 N2.  RED at 6874d5b8: the two channels reached the worker
    interleaved, as twice the samples of one voice track."""
    client, seen, _answer = route
    assert _post(client, _wav(1.0, channels=2)).status_code == 200
    assert seen['counted'] == [1 * 2 * 16000]


def test_no_answer_from_the_worker_is_a_503_as_before(route):
    """GUARD: no mode runs here, or the worker failed."""
    client, _seen, answer = route
    answer['count'] = None
    resp = _post(client, _wav(1.0))
    assert resp.status_code == 503
    assert resp.get_json()['success'] is False


def test_no_audio_is_still_a_400(route):
    client, _seen, _answer = route
    assert client.post('/voice/diarize').status_code == 400
