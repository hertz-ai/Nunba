"""GET /clipboard/latest -- the chat bar's "Paste from clipboard" button.

Demopage.handleClipboardPaste fetches /clipboard/latest and expects
{"text": ...}.  The route lived only on app.py's boot app (gui_app), and
app.py's dispatcher hands this machine's callers to main.py's app as soon as
it exists, where there was no such route: the SPA catch-all answered 200
text/html, r.json() threw, and the button did nothing.  Measured on the
installed build 2026-12-03 (GET :5000/clipboard/latest -> 200 text/html) and
on CI (nunba-core.cy.js "GET /clipboard/latest returns text").

A clipboard holds passwords, so only the page Nunba serves may read it
(routes.auth.require_this_machines_page).  Review of a9eca6f6 measured that
the CSRF guard first used here let a page on another localhost port, and a
rebound DNS name, read it; both are pinned below.

Pinned here:
  - main.py's app answers it with what desktop.clipboard_monitor last saw,
    to a non-browser client and to its own page;
  - a page on another origin gets 403: another localhost port, 127.0.0.1 on
    another port, a foreign site, a rebound Host with or without a Referer;
  - another machine gets 401, from the route's own gate (bare-app test,
    without HARTOS's API gate in front);
  - without HARTOS's local_server_names, or with a HARTOS that has no
    core.auth_local.is_this_servers_page, everything is refused;
  - the check is HARTOS's, imported, with no copy in routes/auth.py;
  - the boot app no longer hands the clipboard out (it had no gate, and
    another machine is served by the boot app until HARTOS's gate is on);
  - app.py starts the monitor, and the monitor records a change and starts
    one thread however often it is started.
"""
import ast
import os
import sys
import types

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# The first test imports main.py: 70 s cold on a local run (2026-12-03),
# past pytest.ini's 60 s.
pytestmark = pytest.mark.timeout(300)

PAGE = 'http://localhost:5000'


@pytest.fixture(scope='module')
def app_client():
    try:
        from main import app
    except Exception as e:
        pytest.skip(f"Flask app not available: {e}")
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def seen(monkeypatch):
    from desktop import clipboard_monitor
    monkeypatch.setattr(clipboard_monitor, '_latest', 'copied words')
    monkeypatch.delenv('NUNBA_CI', raising=False)
    monkeypatch.delenv('NUNBA_API_TOKEN', raising=False)
    return 'copied words'


@pytest.mark.parametrize('headers', [
    {},
    {'Referer': f'{PAGE}/local'},
    {'Origin': PAGE},
], ids=['no-browser-headers', 'own-page-referer', 'own-page-origin'])
def test_the_full_app_answers_its_own_page(app_client, seen, headers):
    r = app_client.get('/clipboard/latest', base_url=PAGE, headers=headers)
    assert r.status_code == 200
    assert r.is_json, r.headers.get('Content-Type')
    assert r.get_json() == {'text': seen}


@pytest.mark.parametrize('base_url,headers', [
    (PAGE, {'Origin': 'http://localhost:8888'}),
    (PAGE, {'Origin': 'http://127.0.0.1:3000'}),
    (PAGE, {'Referer': 'http://localhost:8888/notebook'}),
    (PAGE, {'Origin': 'https://evil.example'}),
    ('http://evil.example:5000', {'Referer': 'http://evil.example:5000/x'}),
    ('http://evil.example:5000', {}),
], ids=['other-localhost-port', 'other-127-port', 'other-port-referer',
        'foreign-site', 'rebound-host-referer', 'rebound-host-no-referer'])
def test_a_page_from_any_other_origin_is_refused(app_client, seen, base_url, headers):
    r = app_client.get('/clipboard/latest', base_url=base_url, headers=headers)
    assert r.status_code == 403
    assert seen not in r.get_data(as_text=True)


def test_another_machine_is_refused(app_client, seen):
    r = app_client.get('/clipboard/latest', base_url=PAGE,
                       environ_base={'REMOTE_ADDR': '192.168.1.20'})
    assert r.status_code == 401
    assert seen not in r.get_data(as_text=True)


def test_main_py_guards_the_route_with_the_page_only_gate(app_client):
    from main import app
    assert getattr(app.view_functions['clipboard_latest'],
                   '_this_machines_page_only', False)


@pytest.fixture
def bare_client(monkeypatch):
    """The gate alone on a bare Flask app: no HARTOS API gate in front, so a
    refusal here is the route's own."""
    from flask import Flask

    from routes.auth import require_this_machines_page
    monkeypatch.delenv('NUNBA_CI', raising=False)
    monkeypatch.delenv('NUNBA_API_TOKEN', raising=False)
    app = Flask(__name__)

    @app.route('/secret')
    @require_this_machines_page
    def secret():
        return 'the secret'
    return app.test_client()


def test_the_gate_itself_refuses_another_machine(bare_client):
    r = bare_client.get('/secret', base_url=PAGE,
                        environ_base={'REMOTE_ADDR': '192.168.1.20'})
    assert r.status_code == 401


def test_the_gate_itself_refuses_another_port_and_serves_its_page(bare_client):
    assert bare_client.get('/secret', base_url=PAGE,
                           headers={'Origin': 'http://localhost:8888'}).status_code == 403
    assert bare_client.get('/secret', base_url=PAGE,
                           headers={'Referer': f'{PAGE}/local'}).status_code == 200


def test_without_hartos_local_server_names_everything_is_refused(bare_client, monkeypatch):
    monkeypatch.setitem(sys.modules, 'core.serve', None)
    r = bare_client.get('/secret', base_url=PAGE, headers={'Referer': f'{PAGE}/local'})
    assert r.status_code == 403


def test_an_older_hartos_without_the_page_check_refuses_everything(bare_client, monkeypatch):
    """An installed HARTOS that predates core.auth_local.is_this_servers_page
    fails closed: the gate refuses even its own page."""
    from core import auth_local
    monkeypatch.delattr(auth_local, 'is_this_servers_page')
    r = bare_client.get('/secret', base_url=PAGE, headers={'Referer': f'{PAGE}/local'})
    assert r.status_code == 403


def test_source_guard_the_page_check_is_hartos_not_a_copy():
    """routes/auth.py imports HARTOS's core.auth_local.is_this_servers_page
    and keeps no origin or Host check of its own (review of #102: the check
    lived here, a parallel of HARTOS's is_safe_csrf_origin)."""
    with open(os.path.join(PROJECT_ROOT, 'routes', 'auth.py'), encoding='utf-8') as fh:
        tree = ast.parse(fh.read())
    imported = {
        (n.module, a.name) for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom) for a in n.names
    }
    assert ('core.auth_local', 'is_this_servers_page') in imported
    assert ('core.serve', 'local_server_names') not in imported
    assert not any(mod in ('urllib.parse', 'urllib') for mod, _ in imported)


def test_the_boot_app_does_not_hand_out_the_clipboard(seen):
    from app import gui_app
    gui_app.config['TESTING'] = True
    with gui_app.test_client() as c:
        r = c.get('/clipboard/latest')
    assert seen not in r.get_data(as_text=True)
    assert not (r.is_json and 'text' in (r.get_json() or {}))


def test_app_py_starts_the_monitor():
    """The button reads '' forever if app.py stops starting the monitor
    (review of a9eca6f6, mutation C: no test went red)."""
    with open(os.path.join(PROJECT_ROOT, 'app.py'), encoding='utf-8') as fh:
        tree = ast.parse(fh.read())
    starts = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and n.func.attr == 'start' and isinstance(n.func.value, ast.Name)
        and n.func.value.id == 'clipboard_monitor'
    ]
    assert starts, 'app.py no longer calls clipboard_monitor.start()'


def test_the_monitor_records_a_change(monkeypatch):
    from desktop import clipboard_monitor
    monkeypatch.setattr(clipboard_monitor, '_latest', '')
    monkeypatch.setitem(sys.modules, 'pyperclip',
                        types.SimpleNamespace(paste=lambda: 'new text'))
    clipboard_monitor.poll_once()
    assert clipboard_monitor.latest() == 'new text'


def test_a_clipboard_that_cannot_be_read_keeps_the_last_text(monkeypatch):
    from desktop import clipboard_monitor
    monkeypatch.setattr(clipboard_monitor, '_latest', 'kept')

    def boom():
        raise RuntimeError('no clipboard (headless)')
    monkeypatch.setitem(sys.modules, 'pyperclip', types.SimpleNamespace(paste=boom))
    clipboard_monitor.poll_once()
    assert clipboard_monitor.latest() == 'kept'


def test_start_runs_one_thread_however_often_it_is_called(monkeypatch):
    from desktop import clipboard_monitor
    started = []

    class _Thread:
        def __init__(self, target, daemon, name):
            self.name = name
            started.append(self)

        def start(self):
            pass

        def is_alive(self):
            return True
    monkeypatch.setattr(clipboard_monitor, '_thread', None)
    monkeypatch.setattr(clipboard_monitor.threading, 'Thread', _Thread)
    clipboard_monitor.start()
    clipboard_monitor.start()
    assert len(started) == 1
    assert started[0].name == 'ClipboardMonitor'
