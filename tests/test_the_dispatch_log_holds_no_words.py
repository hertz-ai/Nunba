"""The chat route's dispatch log line holds counts, never the person's words.

Owner rule C1: the person's words are never logged; counts and scores only.  The
'hevolve_chat dispatch' line logged ``text[:160]`` of every turn, so a child's or a
parent's sentences sat in server.log and gui_app.log (found 2026-12-06 while
counting Whisper's loops from those logs).  It now says how long the turn was
(chars, words) and nothing of what was said.

The route is the real chat_route on a bare Flask app; only the HARTOS chat call,
the orchestrator, the camera and the consent read are doubles, as in
test_a_video_turn_shows_the_face_without_the_camera.py.
"""
import contextlib
import logging
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import Flask

#: A sentence whose every word is easy to find in a log, none of them a log word.
SENTENCE = 'zebraquilt marmalade periwinkle zebraquilt'


@pytest.fixture
def chat(tmp_path, monkeypatch):
    from core import ai_sensing, platform_paths
    from integrations.social import consent_service, models

    from models import orchestrator
    from routes import chatbot_routes as cr
    monkeypatch.setenv('NUNBA_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(platform_paths, '_cached_data_dir', None)
    app = Flask(__name__)
    app.add_url_rule('/chat', view_func=cr.chat_route, methods=['POST'])
    backend = MagicMock(return_value={'text': 'Hello!', '_tier': 'direct'})
    monkeypatch.setattr(cr, 'HEVOLVE_CHAT_AVAILABLE', True)
    monkeypatch.setattr(cr, 'hevolve_chat', backend)
    monkeypatch.setattr(orchestrator, 'get_orchestrator',
                        MagicMock(side_effect=RuntimeError('isolated')))
    monkeypatch.setattr(cr, '_get_vision_service',
                        lambda: SimpleNamespace(store=SimpleNamespace(get_frame=lambda uid: None)))
    monkeypatch.setattr(ai_sensing, '_state', {'mic': False, 'camera': False, 'screen': False})
    monkeypatch.setattr(ai_sensing, '_withheld', {'camera': False, 'screen': False})
    monkeypatch.setattr(ai_sensing, '_answered', set())
    monkeypatch.setattr(consent_service.ConsentService, 'check_consent',
                        staticmethod(lambda *a, **k: False))
    monkeypatch.setattr(models, 'db_session', lambda *a, **k: contextlib.nullcontext(object()))
    # The route's own clock with no wait: cr.time is the process's one time module, and a sleep
    # taken out of it is taken from every background thread too (they spin; CI, 22 Dec).
    monkeypatch.setattr(cr, 'time', SimpleNamespace(**{**vars(time), 'sleep': lambda s: None}))
    return SimpleNamespace(client=app.test_client(), backend=backend)


@pytest.mark.parametrize('mode', ['audio', 'video', 'text'])
def test_the_dispatch_line_counts_the_turn_and_holds_none_of_its_words(chat, caplog, mode):
    caplog.set_level(logging.INFO, logger='routes.chatbot_routes')
    # Each mode is its own turn: the route answers a request id it already answered from
    # that answer, without a second dispatch.
    r = chat.client.post('/chat', json={
        'text': SENTENCE, 'user_id': 'log_privacy_test', 'request_id': f'log_privacy_req_{mode}',
        'media_mode': mode})
    assert r.status_code == 200
    assert chat.backend.called, 'the turn never reached the dispatch'
    lines = [rec.getMessage() for rec in caplog.records
             if 'hevolve_chat dispatch' in rec.getMessage()]
    assert len(lines) == 1, lines
    line = lines[0]
    for word in set(SENTENCE.split()):
        assert word not in line, 'the dispatch line holds a word the person said'
    assert f'chars={len(SENTENCE)}' in line
    assert f'words={len(SENTENCE.split())}' in line
    assert f'media_mode={mode}' in line
