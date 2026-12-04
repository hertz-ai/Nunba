"""A chat turn one test ran is never another test's turn.

_chat_turn keeps an answered turn's reply by (user_id, request_id) for the
page's give-up window and answers a later arrival of that id with it,
running nothing.  Two tests that send the same id must each reach their own
turn: tests/conftest.py's _no_turn_kept_from_another_test empties that
record around every test.  The first test below leaves a finished turn
behind; the second sends the same id and must be run, not answered from
the first.  pytest runs a file's tests in the order they are written.

    python -m pytest tests/test_no_turn_is_kept_between_tests.py -q
"""
import os
import sys
from unittest.mock import patch

import pytest
from flask import Flask, jsonify

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import routes.chatbot_routes as cr  # noqa: E402

pytestmark = pytest.mark.timeout(60)

#: One id, as a module constant, the way the chat route tests name theirs.
RID = 'msg_1795671254000_kept'


def _send(reply):
    """One /chat turn with RID, the turn itself replaced by one that
    answers `reply`; returns (what the page got, how many runs)."""
    app = Flask(__name__)
    app.config['TESTING'] = True
    runs = []

    def run(data):
        runs.append(data)
        return jsonify({'text': reply, 'request_id': data.get('request_id')}), 200

    body = {'text': 'hello', 'user_id': '10202', 'request_id': RID}
    with patch.object(cr, '_run_chat_turn', run), \
            app.test_request_context('/chat', method='POST', json=body):
        response, _status = cr._reply_and_status(cr._chat_turn(body))
        return response.get_json(), len(runs)


def test_a_turn_is_answered_and_kept():
    reply, runs = _send('first test')
    assert runs == 1 and reply['text'] == 'first test'
    # _chat_turn keeps it for a late copy of the same id: what the next
    # test must not see.
    assert ('10202', RID) in cr._FINISHED_TURNS


def test_the_next_test_runs_its_own_turn_with_the_same_id():
    assert not cr._FINISHED_TURNS and not cr._RUNNING_TURNS
    reply, runs = _send('second test')
    assert runs == 1 and reply['text'] == 'second test'
