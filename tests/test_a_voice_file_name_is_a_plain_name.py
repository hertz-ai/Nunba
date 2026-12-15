"""A voice is served by a plain file name only: a name that carries a drive
never reaches a file outside the voice folders.

Review rv_282v, 13 Dec 2026 (HARTOS's /tts/audio/ device-link row): this route
is reachable from an allowed phone off the home network.  Its temp-folder
fallback joined the name onto the temp folder; on Windows a name like
'D:x.wav' carries its own drive, so the join gave a drive-relative path and
any .wav in that drive's current folder was served.

Real route (conftest's client: the app with chatbot_routes registered), real file;
the temp folder is pointed at another drive.

    python -m pytest tests/test_a_voice_file_name_is_a_plain_name.py -q
"""
import os
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

WAV = b'RIFF\x24\x00\x00\x00WAVEfmt private-285'


def test_a_voice_name_that_carries_a_drive_is_refused(client, tmp_path, monkeypatch):
    (tmp_path / 'private_285.wav').write_bytes(WAV)
    monkeypatch.chdir(tmp_path)
    drive = os.path.splitdrive(str(tmp_path))[0] or 'C:'
    other = 'Y:' if drive.upper() == 'Z:' else 'Z:'
    monkeypatch.setattr(tempfile, 'gettempdir', lambda: other + '\\voice-temp')

    r = client.get(f'/tts/audio/{drive}private_285.wav')

    assert WAV not in r.data
    assert r.status_code == 400


def test_a_plain_voice_name_in_the_temp_folder_is_still_served(client, tmp_path, monkeypatch):
    (tmp_path / 'tts_plain_285.wav').write_bytes(WAV)
    monkeypatch.setattr(tempfile, 'gettempdir', lambda: str(tmp_path))

    r = client.get('/tts/audio/tts_plain_285.wav')

    assert r.status_code == 200
    assert r.data == WAV
