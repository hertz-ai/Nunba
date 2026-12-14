"""A voice recording that is not a WAV is recorded as its WAV copy (#169).

Android's voice step records AMR in a 3GP file (Activity_Update_Audio: THREE_GPP + AMR_NB) and,
since #169, sends it to the linked desktop's /upload/audio, as the photo step already did.  Central's
MakeItTalk converts a non-WAV recording to WAV before it records it; this node stored it as sent, a
file the cloning engines do not read, so a tablet-made agent or persona could never speak with its
own recording.  Now the route records a mono 16-bit WAV copy at 16 kHz (MakeItTalk's rate; the
phone's AMR is 8 kHz, which CosyVoice3 refuses) made with HARTOS's one ffmpeg (core.media_bin),
keeps the upload as sent beside it, and records the upload as sent (and says so) when no copy can
be made.

    python -m pytest tests/test_a_phone_voice_is_kept_as_wav.py -q
"""
import io
import os
import sys
import wave
from unittest.mock import Mock

import pytest
from flask import Flask

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from routes import db_routes, upload_routes  # noqa: E402

pytestmark = pytest.mark.timeout(60)

#: The start of a 3GP file as Android's MediaRecorder writes one (an 'ftyp' box, brand 3gp4).
THREE_GPP = b'\x00\x00\x00\x18ftyp3gp4\x00\x00\x00\x00isom3gp4' + bytes(64)


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    """This node with its DB and its uploads in a temp dir; returns the audio dir."""
    monkeypatch.setattr(db_routes, 'DB_PATH', tmp_path / 'nunba_db.sqlite')
    db_routes._init_db()
    root = tmp_path / 'uploads'
    for attr, sub in (('AVATAR_DIR', 'avatars'), ('AUDIO_DIR', 'audio')):
        (root / sub).mkdir(parents=True)
        monkeypatch.setattr(upload_routes, attr, root / sub)
    monkeypatch.setattr(upload_routes, 'UPLOAD_DIR', root)
    return root / 'audio'


@pytest.fixture
def client(uploads):
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(upload_routes.upload_bp)
    return app.test_client()


@pytest.fixture
def ffmpeg(monkeypatch):
    """HARTOS's ffmpeg as a test sets it: 'writes' (a WAV at the output path), 'fails' (exit 1),
    'raises' (no ffmpeg here), 'writes nothing' (exit 0 and no file); the argument lists it got."""
    from core import media_bin
    from core.subprocess_safe import BoundedResult
    state = {'does': 'writes', 'calls': []}

    def run_ffmpeg(args, *, timeout_s):
        state['calls'].append(list(args))
        if state['does'] == 'raises':
            raise media_bin.MediaToolMissing('ffmpeg was not found')
        if state['does'] == 'fails':
            return BoundedResult(returncode=1, stdout='', stderr='Invalid data found', timed_out=False)
        if state['does'] == 'writes':
            with wave.open(args[-1], 'wb') as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(16000)
                w.writeframes(bytes(3200))
        return BoundedResult(returncode=0, stdout='', stderr='', timed_out=False)
    monkeypatch.setattr(media_bin, 'run_ffmpeg', run_ffmpeg)
    return state


@pytest.fixture
def warning(monkeypatch):
    said = Mock()
    monkeypatch.setattr(upload_routes.logger, 'warning', said)
    return said


def _send(client, data, filename):
    resp = client.post('/upload/audio', data={
        'audio': (io.BytesIO(data), filename), 'user_id': '7', 'request_id': 'req-1'},
        content_type='multipart/form-data')
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def _recorded_url(voice_id):
    conn = db_routes._get_db()
    try:
        return conn.execute("SELECT voice_sample_url FROM voice_sample WHERE voice_id = ?",
                            (voice_id,)).fetchone()['voice_sample_url']
    finally:
        conn.close()


def test_a_phones_amr_recording_is_recorded_as_its_wav_copy(client, uploads, ffmpeg):
    got = _send(client, THREE_GPP, 'Voice_20261206_234512.3gp')
    assert got['voice_sample_url'].endswith('.wav') and got['file_name'].endswith('.wav')
    assert got['audio_url'] == got['voice_sample_url'] == f"/uploads/audio/{got['file_name']}"
    assert _recorded_url(got['voice_id']) == got['voice_sample_url']
    (args,) = ffmpeg['calls']
    sent = args[args.index('-i') + 1]
    assert sent.endswith('.3gp') and os.path.isfile(sent)  # the upload as sent is kept
    assert args[-1] == str(uploads / got['file_name'])
    assert ['-ac', '1'] == args[args.index('-ac'):args.index('-ac') + 2]
    # 16 kHz, MakeItTalk's rate: the phone's AMR is 8 kHz, which CosyVoice3 refuses (R2-1).
    assert ['-ar', '16000'] == args[args.index('-ar'):args.index('-ar') + 2]


def test_a_wav_is_recorded_as_sent_and_never_converted(client, ffmpeg):
    with io.BytesIO() as buf:
        with wave.open(buf, 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(bytes(3200))
        got = _send(client, buf.getvalue(), 'voice.wav')
    assert ffmpeg['calls'] == []
    assert got['voice_sample_url'].endswith('.wav')


@pytest.mark.parametrize('does', ['fails', 'raises', 'writes nothing'])
def test_a_recording_with_no_wav_copy_is_recorded_as_sent_and_said(client, ffmpeg, warning, does):
    ffmpeg['does'] = does
    got = _send(client, THREE_GPP, 'Voice_20261206_234512.3gp')
    assert got['voice_sample_url'].endswith('.3gp')
    assert _recorded_url(got['voice_id']) == got['voice_sample_url']
    said = [c for c in warning.call_args_list if 'could not be made a WAV' in str(c.args[0])]
    assert len(said) == 1 and said[0].kwargs.get('exc_info') is True


def test_the_real_ffmpeg_makes_a_mono_16_bit_16_khz_wav(client, uploads, tmp_path):
    """The arguments as HARTOS's ffmpeg runs them, on an 8 kHz stereo recording ffmpeg itself made
    (8 kHz as the phone's AMR-NB is; AAC in M4A, which every ffmpeg build encodes, where the AMR
    encoder is not in every build).  The phone names its AMR '.mp3': any non-WAV name is converted."""
    from core import media_bin
    if not media_bin.get_ffmpeg():
        pytest.skip('no ffmpeg on this machine (core.media_bin.get_ffmpeg)')
    source = tmp_path / 'made.m4a'
    made = media_bin.run_ffmpeg(['-nostdin', '-y', '-f', 'lavfi', '-i',
                                 'sine=frequency=220:duration=1:sample_rate=8000',
                                 '-ac', '2', '-ar', '8000', '-c:a', 'aac', str(source)],
                                timeout_s=30)
    assert made.returncode == 0, made.stderr[-400:]
    got = _send(client, source.read_bytes(), 'AUDIO_20261206_234512.mp3')
    assert got['file_name'].endswith('.wav')
    with wave.open(str(uploads / got['file_name']), 'rb') as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 16000)
        assert w.getnframes() > 0
