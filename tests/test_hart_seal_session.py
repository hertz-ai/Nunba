"""A seal removes the onboarding session the ceremony actually used.

The ceremony keys its HARTOS onboarding session by a fresh key per mount
(landing-page/src/components/HART/ceremonySession.js), not by the user id,
so a reload never resumes a half-finished session.  The seal used to remove
the session by the user id only, so every ceremony's session stayed in
hartos.hart_onboarding._sessions for good (Nunba #39 review, 22 Dec).

The page now sends that key as `session_key` with the seal; these tests run
the real seal handler against the real session store, with only the name
registry's answer stubbed.
"""

import os
import sys

import pytest
from flask import Flask

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

hart_onboarding = pytest.importorskip('hartos.hart_onboarding')

import routes.chatbot_routes as cr  # noqa: E402

KEY = 'hart-ceremony-test-key'


@pytest.fixture
def sessions(monkeypatch):
    """The real session store, emptied for the test and restored after."""
    monkeypatch.setattr(hart_onboarding, '_sessions', {})
    return hart_onboarding._sessions


def _seal(monkeypatch, body, sealed=True):
    monkeypatch.setattr(hart_onboarding.HARTNameRegistry, 'seal_name',
                        staticmethod(lambda **kw: sealed))
    with Flask(__name__).test_request_context(
            '/api/hart/seal', method='POST',
            json={'user_id': 'u1', 'name': 'ava', **body}):
        resp = cr.hart_seal()
    return resp[1] if isinstance(resp, tuple) else resp.status_code


def test_a_seal_removes_the_session_under_the_ceremony_key(monkeypatch, sessions):
    hart_onboarding.get_or_create_session(KEY)
    hart_onboarding.get_or_create_session('another-ceremony')

    assert _seal(monkeypatch, {'session_key': KEY}) == 200

    assert KEY not in sessions
    assert 'another-ceremony' in sessions


def test_a_seal_without_a_key_still_removes_the_user_session(monkeypatch, sessions):
    hart_onboarding.get_or_create_session('u1')

    assert _seal(monkeypatch, {}) == 200

    assert 'u1' not in sessions


def test_a_taken_name_keeps_the_session(monkeypatch, sessions):
    # 409: the page tries the next candidate; nothing is sealed yet.
    hart_onboarding.get_or_create_session(KEY)

    assert _seal(monkeypatch, {'session_key': KEY}, sealed=False) == 409

    assert KEY in sessions


@pytest.mark.parametrize('bad_key', [['a'], {'k': 1}, 7, ''])
def test_a_malformed_key_does_not_turn_a_seal_into_an_error(monkeypatch, sessions, bad_key):
    hart_onboarding.get_or_create_session('u1')

    assert _seal(monkeypatch, {'session_key': bad_key}) == 200

    assert 'u1' not in sessions
