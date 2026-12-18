"""Every final the page's open mic sends is a turn, like a typed message.

Owner 2026-11-30 19:34 IST agreed the open mic's "is this for me?" judge and
the "Heard - not for me" row go; 2026-12-01: "i still see Heard - not for me,
i thought we already removed as per yesterday's discussion".  Until then this
node answered an open-mic turn that HARTOS marked not_addressed with empty
text and not_addressed: True (routes/chatbot_routes.py), and the page showed
the person's words muted with nothing answering them.  HARTOS no longer sends
the mark and this node no longer reads it: an open-mic turn's reply is built
exactly as a typed turn's.  The mark itself still reaches HARTOS, which keeps
one rule for it: an open-mic final is never answered "send the same message
again".

The harness of tests/test_reel_attachments_passthrough.py: HARTOS's
in-process app is a stand-in answering /chat, and no model server, network
or TTS is touched.

    .venv/Scripts/python.exe -m pytest tests/test_an_open_mic_final_is_a_turn.py -q -p no:cacheprovider
"""
import itertools

import pytest

from tests.test_reel_attachments_passthrough import (  # noqa: F401
    PROMPT_ID,
    _built,
    _fresh_sessions,
    app,
    client,
    hartos,
    llama_config,
    prompts_dir,
)

#: What a typed turn's reply carries that can differ from turn to turn.
_PER_TURN = ('request_id', 'timestamp')

_turn_numbers = itertools.count(1)


def _rid(kind):
    """A fresh turn id.  This node answers a request id it has already run
    with that first turn's reply (one turn per id), so a reused id would
    hand one test's reply to the next."""
    return f'msg_17960000{next(_turn_numbers):05d}_{kind}'


def _turn(client, request_id, **fields):
    return client.post('/chat', json={
        'text': 'what is the weather', 'user_id': '10202', 'prompt_id': PROMPT_ID,
        'request_id': request_id, 'media_mode': 'text', **fields})


def _open_and_typed(client, hartos, reply):
    """The same HARTOS reply, to an open-mic final and to a typed turn."""
    _built(hartos.prompts_dir)
    hartos.state['reply'] = reply
    opened = _turn(client, _rid('open'), open_mic=True)
    typed = _turn(client, _rid('type'))
    assert opened.status_code == typed.status_code
    strip = lambda body: {k: v for k, v in body.items() if k not in _PER_TURN}  # noqa: E731
    return strip(opened.get_json()), strip(typed.get_json())


def test_the_open_mic_mark_still_reaches_hartos(client, hartos):
    _built(hartos.prompts_dir)
    _turn(client, _rid('mark'), open_mic=True)
    assert hartos.seen[-1]['open_mic'] is True


def test_an_open_mic_final_is_answered_as_a_typed_turn_is(client, hartos):
    opened, typed = _open_and_typed(client, hartos, {'response': 'It is sunny today.'})
    assert opened['text'] == 'It is sunny today.'
    assert opened == typed


@pytest.mark.parametrize('words', ['', 'It is sunny today.'])
def test_a_reply_that_still_says_not_addressed_is_read_as_any_reply(client, hartos, words):
    """An older HARTOS may still mark the reply: this node never turns it into
    silence or passes the verdict on."""
    opened, typed = _open_and_typed(client, hartos, {
        'response': words, 'addressed': False, 'not_addressed': True,
        'reason': 'talking to the audience'})
    assert 'not_addressed' not in opened
    assert 'addressed' not in opened
    assert opened == typed


# ---------------------------------------------------------------------------
# A final HARTOS KEPT while the person's own turn is running (rv_36c0 F1 on
# 524b01f7).  HARTOS 056c57d0e answers it with exactly this body
# (hart_intelligence_entry._admit_chat_turn): no words, kept: True.  It is an
# acknowledgement, not an answer: the kept words are answered by the agent
# when the running turn ends.  Before the forward fix the empty text fell
# into Tier 2 and the raw llama-server answered the room's words at once,
# persona-less, spoken in audio mode; with llama down the person was told
# "send your message again".
# ---------------------------------------------------------------------------
KEPT_FINAL = {'text': '', 'response': '', 'kept': True,
              'reason': 'received while answering an earlier message; answered with it'}


def test_the_kept_reply_has_one_shape_whoever_writes_it(client, hartos, llama_up):
    """Review rv_a14d F7: this route wrote the kept reply out twice (the
    pass-through of HARTOS's and the copy of a running turn), with different
    keys.  One builder writes both: the same keys, HARTOS's reason passed on,
    and the agent on the pass-through."""
    import routes.chatbot_routes as cr
    _built(hartos.prompts_dir)
    hartos.state['reply'] = dict(KEPT_FINAL)
    passed_on = _turn(client, _rid('shape'), open_mic=True).get_json()
    with client.application.app_context():
        copy = cr._a_copy_answered_at_once('msg_1795671254000_copy01').get_json()
    assert passed_on['reason'] == KEPT_FINAL['reason']
    assert passed_on['text'] == passed_on['response'] == ''
    assert set(passed_on) - {'agent_id'} == set(copy)
    for key in ('kept', 'success', 'agent_type', 'source', 'text', 'response'):
        assert passed_on[key] == copy[key], key


class _LlamaReply:
    def __init__(self, body):
        self._body = body

    def json(self):
        return self._body


@pytest.fixture
def llama_up(monkeypatch):
    """The raw llama-server is healthy; every call to it is recorded."""
    import llama.llama_config as lc
    import routes.chatbot_routes as cr
    calls = []

    def post(url, json=None, timeout=None, **kw):
        calls.append(url)
        return _LlamaReply({'choices': [{'message': {'content': 'BARE MODEL ANSWER'}}]})

    monkeypatch.setattr(lc, 'check_llama_health', lambda: True)
    monkeypatch.setattr(lc, 'get_llama_endpoint', lambda: 'http://127.0.0.1:1')
    monkeypatch.setattr(cr.requests, 'post', post)
    return calls


@pytest.mark.parametrize('media_mode', ['text', 'audio'])
def test_a_kept_final_is_acknowledged_not_answered_by_the_bare_model(
        client, hartos, llama_up, media_mode):
    _built(hartos.prompts_dir)
    hartos.state['reply'] = dict(KEPT_FINAL)
    body = _turn(client, _rid('kept'), open_mic=True, media_mode=media_mode).get_json()
    assert llama_up == [], 'the raw llama-server answered a final HARTOS kept'
    assert hartos.spoken == [], 'a kept final was spoken'
    assert body['kept'] is True
    assert body['text'] == ''
    assert body.get('source') != 'llama_local'


def test_a_kept_final_with_the_engine_down_is_never_asked_again(client, hartos):
    _built(hartos.prompts_dir)
    hartos.state['reply'] = dict(KEPT_FINAL)
    body = _turn(client, _rid('kept_down'), open_mic=True).get_json()
    assert body['kept'] is True
    assert 'again' not in (body.get('text') or '').lower()


def test_a_held_reply_reaches_the_page_marked_held_and_is_shown(client, hartos, llama_up):
    """HARTOS 781b4c432: a held reply ('...say it again once that answer
    arrives') is typed held: True.  Its words still show; the mark rides to
    the page, which keeps the running turn current."""
    _built(hartos.prompts_dir)
    words = ('This conversation is still answering an earlier message, so I '
             'could not take what you just said. Please say it again once '
             'that answer arrives.')
    hartos.state['reply'] = {'response': words, 'held': True}
    body = _turn(client, _rid('held'), open_mic=True).get_json()
    assert body['text'] == words
    assert body.get('held') is True
    assert llama_up == []


def test_a_typed_reply_with_words_is_unchanged_by_the_kept_rule(client, hartos, llama_up):
    """ANTI-VACUITY: only HARTOS's kept mark short-cuts the route."""
    _built(hartos.prompts_dir)
    hartos.state['reply'] = {'response': 'It is sunny today.'}
    body = _turn(client, _rid('words')).get_json()
    assert body['text'] == 'It is sunny today.'
    assert 'kept' not in body
