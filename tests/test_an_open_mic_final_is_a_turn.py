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
