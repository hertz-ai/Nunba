"""A person's turn while their phone streams its camera here and the owner's saved No for the camera
feed refuses every frame raises the existing camera ask, once, for the turn's own agent (#251, #153).

Owner 10 Dec 2026 ~10:16 IST, on the tablet: "the camera stream is active I asked do you see me and it
says here's your quick lesson".  The desktop held a saved No for the camera feed (server.log 9 Dec
23:49:26 "Feed camera restored from saved consent: No"): HARTOS's FrameStore dropped every phone frame
while /api/vision/frame answered 204, and the turn (prompt 365, request 2776eed2) was answered blind with
no ask.  The one camera ask is HARTOS consent_service.ask_owner (owner 2026-12-08: "every new task that
needs the camera sends one card, even after an earlier No"); only the camera tools called it, and the
365 recipe called none.  A frame names no agent, and with no agent the owner's blanket No stands
(ask_owner: OWNER_SAID_NO, nobody asked), so the turn, which names its agent, asks.
"""
import contextlib
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from flask import Flask

USER = '10202'


@pytest.fixture
def chat(tmp_path, monkeypatch):
    from core import platform_paths

    from models import orchestrator
    from routes import chatbot_routes as cr
    from routes import upload_routes as uploads
    monkeypatch.setenv('NUNBA_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(platform_paths, '_cached_data_dir', None)
    app = Flask(__name__)
    app.add_url_rule('/chat', view_func=cr.chat_route, methods=['POST'])
    backend = MagicMock(return_value={'text': 'Hello!', '_tier': 'direct'})
    monkeypatch.setattr(cr, 'HEVOLVE_CHAT_AVAILABLE', True)
    monkeypatch.setattr(cr, 'hevolve_chat', backend)
    monkeypatch.setattr(orchestrator, 'get_orchestrator', MagicMock(side_effect=RuntimeError('isolated')))
    described = MagicMock(return_value='a person waving')
    monkeypatch.setattr(uploads, '_describe_image_via_llm', described)
    # The store as the saved No leaves it: no frame for anyone; the phone's stamp says whether it streams.
    phone = {'live': True}
    store = SimpleNamespace(get_frame=lambda uid: None,
                            phone_camera_live=lambda uid: phone['live'] and str(uid) == USER)
    monkeypatch.setattr(cr, '_get_vision_service', lambda: SimpleNamespace(store=store))
    from core import ai_sensing
    from integrations.social import consent_service, models
    # The real gate, holding the saved No for the camera feed (restore_feed_answers at boot).
    monkeypatch.setattr(ai_sensing, '_state', {'mic': False, 'camera': False, 'screen': False})
    monkeypatch.setattr(ai_sensing, '_withheld', {'camera': True, 'screen': False})
    monkeypatch.setattr(ai_sensing, '_answered', {'camera'})
    monkeypatch.setattr(consent_service.ConsentService, 'check_consent',
                        staticmethod(lambda *a, **k: False))
    monkeypatch.setattr(models, 'db_session', lambda *a, **k: contextlib.nullcontext(object()))
    # The route's own clock with no wait: cr.time is the process's one time module, and a sleep
    # taken out of it is taken from every background thread too (they spin; CI, 22 Dec).
    monkeypatch.setattr(cr, 'time', SimpleNamespace(**{**vars(time), 'sleep': lambda s: None}))
    # The reply is not spoken.  Real, _fire_nunba_tts's nunba-tts thread
    # outlived the turn and spoke 'Hello!' into the next test's stand-in voices
    # (macOS CI run 49803268501, test_a_reply_keeps_its_voice_through_a_model_load).
    monkeypatch.setattr(cr, '_fire_nunba_tts', lambda *a, **k: None)
    asks = []

    def ask_owner(consent_type, reason='', prompt_id=None, *, turn_user=None):
        from core.agent_tools import camera_task_id
        asks.append(SimpleNamespace(consent_type=consent_type, reason=reason, prompt_id=prompt_id,
                                    turn_user=turn_user, task=camera_task_id()))
        return consent_service.OWNER_ASKED
    monkeypatch.setattr(consent_service, 'ask_owner', ask_owner)
    from hartos.threadlocal import thread_local_data
    held = thread_local_data.get_request_id()
    thread_local_data.set_request_id('an-earlier-request')
    yield SimpleNamespace(client=app.test_client(), backend=backend, described=described, phone=phone,
                          asks=asks, sensing=ai_sensing, thread_local=thread_local_data)
    thread_local_data.set_request_id(held)


def _turn(chat, **extra):
    body = {'text': 'do you see me', 'user_id': USER, 'request_id': 'tablet-req-251',
            'media_mode': 'video', 'prompt_id': 365}
    body.update(extra)
    return chat.client.post('/chat', json=body)


def test_a_turn_with_the_phone_camera_refused_asks_the_owner_once(chat):
    r = _turn(chat)
    assert r.status_code == 200, r.json
    assert len(chat.asks) == 1, 'one ask for the turn, not one per frame or poll'
    ask = chat.asks[0]
    assert ask.consent_type == 'camera_capture'
    assert ask.prompt_id == '365', "the turn's own agent: its chat gets the card"
    assert ask.turn_user == USER
    assert ask.reason.startswith('Camera access needed')
    chat.described.assert_not_called()


def test_the_ask_is_keyed_to_this_turn_and_the_thread_is_left_as_it_was(chat):
    """ask_owner keys a No for one request by camera_task_id (owner 12-08: a No stops repeat cards
    within that request only), so the ask runs under this turn's id, never a stale one."""
    from core.llm_outbound_logger import turn_request_id
    assert _turn(chat).status_code == 200
    assert chat.asks[0].task not in ('', 'an-earlier-request')
    assert turn_request_id() == '', "the turn's binding does not outlive the ask"
    assert chat.thread_local.get_request_id() == 'an-earlier-request'


@pytest.mark.parametrize('mode', ['audio', 'text'])
def test_the_camera_is_input_in_every_mode(chat, mode):
    """Owner 27 Nov: "media mode is primaryly for output and not input"."""
    assert _turn(chat, media_mode=mode).status_code == 200
    assert len(chat.asks) == 1


def test_no_phone_streaming_asks_nobody(chat):
    chat.phone['live'] = False
    assert _turn(chat).status_code == 200
    assert chat.asks == []


def test_the_eye_buttons_cut_asks_nobody(chat):
    """The eye button is the human's hard cut: no card argues with it."""
    chat.sensing._state['camera'] = True
    assert _turn(chat).status_code == 200
    assert chat.asks == []


def test_an_open_feed_asks_nobody(chat):
    chat.sensing._withheld['camera'] = False
    assert _turn(chat).status_code == 200
    assert chat.asks == []


def test_the_default_assistant_asks_under_the_same_agent_rule(chat):
    """No prompt and the legacy 'local_assistant' key: no agent, as the turn's consent read files it."""
    r = chat.client.post('/chat', json={'text': 'do you see me', 'user_id': USER,
                                        'request_id': 'tablet-req-251b', 'media_mode': 'video',
                                        'agent_id': 'local_assistant'})
    assert r.status_code == 200
    assert [a.prompt_id for a in chat.asks] == [None]


def test_the_turn_is_told_the_owner_was_asked(chat):
    """Not blind: the turn that sent the card tells the model, in the camera tool's own words for a sent
    ask (hartos.helper, OWNER_ASKED), so it can say it cannot see yet and that the owner was asked."""
    assert _turn(chat).status_code == 200
    sent = chat.backend.call_args.kwargs['text']
    assert 'has been asked to allow the camera' in sent, sent
    assert 'the card now showing' in sent, sent
    assert sent.endswith('USER QUESTION: do you see me'), sent


def test_no_card_sent_leaves_the_question_as_it_was(chat, monkeypatch):
    from integrations.social import consent_service
    monkeypatch.setattr(consent_service, 'ask_owner',
                        lambda *a, **k: consent_service.OWNER_SAID_NO)
    assert _turn(chat).status_code == 200
    assert chat.backend.call_args.kwargs['text'] == 'do you see me'


def test_a_failing_ask_does_not_fail_the_turn(chat, monkeypatch):
    from integrations.social import consent_service

    def broken(*a, **k):
        raise RuntimeError('consent store down')
    monkeypatch.setattr(consent_service, 'ask_owner', broken)
    r = _turn(chat)
    assert r.status_code == 200, r.json
    assert chat.backend.call_count == 1
