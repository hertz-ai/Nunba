"""Opening an agent on the desktop page tells HARTOS's face which agent is in front (#195).

Owner 12-08: "when the video agent is loaded it shd be auto loaded isn;t".  The desktop page loads
an agent's history when it is opened, GET /conversation?topic=agent_<prompt_id> (landing-page
serverChatHistory.restoreServerHistory, through Demopage loadMessagesFromStorage), and that told
HARTOS nothing.  Now it also calls avatarforcing_tool.agent_opened(prompt_id), which returns at
once (its work runs on its own thread).  The Android app never makes this request, so an open on
a phone sends nothing.  A lookup of one request's rows (request_id) is not an open.  The history
read never fails because of it.

    python -m pytest tests/test_opening_an_agent_tells_the_face.py -q
"""
import pytest

from tests.test_db_routes import client, db_app, tmp_nunba_dir  # noqa: F401 (fixtures)


@pytest.fixture
def opened(monkeypatch):
    import integrations.service_tools.avatarforcing_tool as af
    calls = []
    monkeypatch.setattr(af, 'agent_opened', lambda prompt_id: calls.append(prompt_id))
    return calls


def test_an_agents_history_load_tells_the_face_it_was_opened(client, opened):  # noqa: F811
    """Red today: conversation() GET (routes/db_routes.py :360-385) calls nothing."""
    r = client.get('/conversation?user_id=u1&topic=agent_1796&limit=1000')
    assert r.status_code == 200
    assert opened == ['1796']


@pytest.mark.parametrize('query', [
    '/conversation?user_id=u1&topic=agent_1796&request_id=r1',   # one request's rows
    '/conversation?user_id=u1&topic=art',                          # not an agent's history
    '/conversation?user_id=u1&topic=agent_x1',                     # not an agent id
    '/conversation?user_id=u1',                                    # no topic
], ids=['request_lookup', 'other_topic', 'not_an_id', 'no_topic'])
def test_other_reads_are_not_an_open(client, opened, query):  # noqa: F811
    assert client.get(query).status_code == 200
    assert opened == []


def test_the_history_is_read_when_the_face_cannot_be_told(client, monkeypatch):  # noqa: F811
    """agent_opened's one failure in the request: its thread does not start (Thread.start raises
    RuntimeError).  The history is still read; any other error propagates (owner 12-08)."""
    import integrations.service_tools.avatarforcing_tool as af

    def broken(prompt_id):
        raise RuntimeError("can't start new thread")
    monkeypatch.setattr(af, 'agent_opened', broken)
    r = client.get('/conversation?user_id=u1&topic=agent_1796')
    assert r.status_code == 200 and r.get_json() == []


def test_any_other_face_error_is_not_swallowed(client, monkeypatch):  # noqa: F811
    """Owner 12-08: catch only the expected failure.  Red before (an `except Exception` read the
    history and logged): a bug in the face tool fails the read loudly instead (the app is in
    TESTING mode, so the error reaches the test client)."""
    import integrations.service_tools.avatarforcing_tool as af

    def buggy(prompt_id):
        raise KeyError('a bug in the face tool')
    monkeypatch.setattr(af, 'agent_opened', buggy)
    with pytest.raises(KeyError, match='a bug in the face tool'):
        client.get('/conversation?user_id=u1&topic=agent_1796')
