"""Live-app tests drive the installed Nunba only when NUNBA_LIVE_URL names it.

On 2026-12-08 tests/e2e/conftest.py fell back to http://localhost:5000, the
owner's installed Nunba, whenever it answered: journey J260 set a dummy key
on its Providers page and turned a provider off in its saved registry, and
J150 put a chat turn in its history.  Four other places had the same default
(review rv_stepA, finding 5): the journey live mode (NUNBA_USE_LIVE=1),
_live_client's live_nunba, J210 and tests/test_e2e_live.py.  Each now asks
the one picker, tests/e2e/conftest.py _pick_live_base_url.

Nothing here sends a request: requests.get is replaced, and only :5000
"answers".
"""
import pytest
import requests

from tests.journey._live_client import live_nunba  # noqa: F401  (fixture under test)


class _Up:
    status_code = 200
    ok = True
    text = 'operational'


@pytest.fixture
def only_the_installed_app_answers(monkeypatch):
    def get(url, *args, **kwargs):
        if url.startswith(('http://localhost:5000', 'http://127.0.0.1:5000')):
            return _Up()
        raise requests.ConnectionError('nothing listens there')

    monkeypatch.setattr(requests, 'get', get)
    monkeypatch.delenv('NUNBA_LIVE_URL', raising=False)
    monkeypatch.delenv('NUNBA_COVERAGE_STRICT', raising=False)


def test_the_e2e_fixture_does_not_pick_it(only_the_installed_app_answers, monkeypatch):
    from tests.e2e.conftest import _pick_live_base_url
    assert _pick_live_base_url() is None
    monkeypatch.setenv('NUNBA_LIVE_URL', 'http://localhost:5000')
    assert _pick_live_base_url() == 'http://localhost:5000'


def test_journey_live_mode_does_not_pick_it(only_the_installed_app_answers,
                                            monkeypatch, request):
    monkeypatch.setenv('NUNBA_USE_LIVE', '1')
    with pytest.raises(pytest.skip.Exception):
        request.getfixturevalue('nunba_flask_app')


def test_the_live_client_does_not_pick_it(only_the_installed_app_answers, request):
    with pytest.raises(pytest.skip.Exception):
        request.getfixturevalue('live_nunba')


def test_j210_does_not_pick_it(only_the_installed_app_answers):
    from tests.journey import test_J210_portuguese_tts_routable as j210
    assert not j210._live_reachable()


def test_the_e2e_live_suite_does_not_pick_it(only_the_installed_app_answers):
    import tests.test_e2e_live as e2e_live
    assert ':5000' not in (e2e_live.BASE or '')
    assert e2e_live._live_base() is None
