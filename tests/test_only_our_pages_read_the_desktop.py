"""Which web pages may read the desktop's answers is ONE rule, main.py's.

Measured live on 16 Dec 2026, build #52: the app told every website's page it
may read its answers (Access-Control-Allow-Origin: *), and a caller on this
machine needs no sign-in.  Chrome and Edge ask the person before a page may
reach this machine.  Once that was allowed, a page on https://example.com read
the agents of the account in use here (GET /prompts) and was told in advance
that it may post to /chat.

main.py's rule (_is_allowed_origin) was right and its own tests were green:
they ask main.py's app, and the desktop serves that app only after app.py has
worked on it.  app.py put three answers of its own on it, and they won.  So
the desktop is built here the way Nunba.exe builds it, by app.py's own
_import_main_app and start_flask, and asked through the dispatcher it serves.
Two apps answer there: the full one, and the boot page's (gui_app), which
stays the only one when main.py fails to load.
"""
import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# The child builds the whole desktop: 17 to 39 s measured, and pytest.ini's
# 60 s ends the run without naming a test.  Its own limit below comes first.
pytestmark = pytest.mark.timeout(300)

OURS = ['http://localhost:5000', 'http://127.0.0.1:5000', 'http://localhost:3000',
        'https://hevolve.ai']
STRANGERS = ['https://example.com', 'null',
             # our address is in the name; the site is not ours
             'http://localhost.evil.example', 'http://127.0.0.1.evil.example']
NO_PAGE = ''        # a caller that is not a web page sends no Origin

# A child process: app.py runs main.py under a second name, and start_flask
# would serve on a port.
_BUILD_THE_DESKTOP_AND_ASK = '''
import asyncio, json, sys, threading
root, answers_file, origins = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
sys.argv = ["app.py"]
sys.path.insert(0, root)
from tests.hermetic_run import install
install()
import waitress
from werkzeug.test import Client
import app

# No sibling repo is reinstalled and no background service starts.
app._refresh_sibling_deps = lambda _dir: None
_start = threading.Thread.start
def start_unless_a_background_service(self):
    if self.name != "BackgroundServices":
        _start(self)
threading.Thread.start = start_unless_a_background_service

def start_flask_without_a_port():
    real = asyncio.run, waitress.serve
    asyncio.run = lambda coro, **_: coro.close()
    waitress.serve = lambda *_, **__: None
    try:
        app.start_flask()
    finally:
        asyncio.run, waitress.serve = real

def ask(method, path):
    answers = {}
    for origin in origins:
        headers = {"Origin": origin} if origin else {}
        if method == "OPTIONS":
            headers.update({"Access-Control-Request-Method": "POST",
                            "Access-Control-Request-Headers": "content-type"})
        reply = Client(app._dynamic_wsgi_app).open(
            path, method=method, headers=headers,
            environ_base={"REMOTE_ADDR": "127.0.0.1"})
        answers[origin] = {
            "status": reply.status_code,
            "may_read": reply.headers.get("Access-Control-Allow-Origin"),
            "with_sign_in": reply.headers.get("Access-Control-Allow-Credentials"),
            "depends_on": reply.headers.get("Vary", "").lower()}
    return answers

desktop = {}
start_flask_without_a_port()
desktop["boot page: GET /prompts"] = ask("GET", "/prompts")
desktop["boot page: OPTIONS /chat"] = ask("OPTIONS", "/chat")
app._import_main_app()
start_flask_without_a_port()
desktop["full app: GET /status"] = ask("GET", "/status")
desktop["full app: OPTIONS /chat"] = ask("OPTIONS", "/chat")
with open(answers_file, "w", encoding="utf-8") as f:
    json.dump(desktop, f)
'''

BOOT_PAGE = ['boot page: GET /prompts', 'boot page: OPTIONS /chat']
FULL_APP = ['full app: GET /status', 'full app: OPTIONS /chat']


@pytest.fixture(scope='module')
def desktop(tmp_path_factory):
    """{what was asked: {the page that asked: the answer}}"""
    home = tmp_path_factory.mktemp('desktop')
    answers = home / 'answers.json'
    # The child imports no pytest, so HARTOS does not take it for a test run
    # (core.platform_paths.under_test) and would work in the person's own
    # folders: their keys, ids, database and server.log.
    private = {name: str(home) for name in ('HOME', 'USERPROFILE', 'NUNBA_DATA_DIR')}
    done = subprocess.run(
        [sys.executable, '-c', _BUILD_THE_DESKTOP_AND_ASK, str(ROOT), str(answers),
         json.dumps(OURS + STRANGERS + [NO_PAGE])],
        cwd=ROOT, env={**os.environ, **private, 'NUNBA_SKIP_SINGLE_INSTANCE': '1'},
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=240)
    assert answers.is_file(), (done.stdout + done.stderr)[-4000:]
    return json.loads(answers.read_text(encoding='utf-8'))


@pytest.mark.parametrize('origin', STRANGERS)
@pytest.mark.parametrize('asked', BOOT_PAGE + FULL_APP)
def test_another_websites_page_is_not_told_it_may_read(desktop, asked, origin):
    answer = desktop[asked][origin]
    assert (answer['may_read'], answer['with_sign_in']) == (None, None)


@pytest.mark.parametrize('origin', OURS)
@pytest.mark.parametrize('asked', FULL_APP)
def test_our_own_pages_still_read_the_desktop(desktop, asked, origin):
    answer = desktop[asked][origin]
    assert answer['status'] == 200
    assert (answer['may_read'], answer['with_sign_in']) == (origin, 'true')


@pytest.mark.parametrize('asked', FULL_APP)
def test_an_answer_says_it_depends_on_the_page_that_asked(desktop, asked):
    """The header differs by page, so a copy a browser kept for one page is
    not the answer for another (Vary: Origin), whoever asked first."""
    missing = [origin for origin, answer in desktop[asked].items()
               if 'origin' not in answer['depends_on']]
    assert missing == []


def test_source_guard_one_file_answers_which_pages_may_read():
    """Labelled source guard, beside the tests above: a second answer would
    win again without failing them if it sat on a route they do not ask.
    Every file the app runs is read; scripts/ and tests/ are not the app."""
    tracked = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '*.py'],
                             capture_output=True, text=True, timeout=60)
    assert tracked.returncode == 0, tracked.stderr
    answering = set()
    for name in tracked.stdout.split():
        if name.startswith(('scripts/', 'tests/')):
            continue
        for node in ast.walk(ast.parse((ROOT / name).read_text(encoding='utf-8'))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                named = node.value.lower() == 'access-control-allow-origin'
            elif isinstance(node, ast.ImportFrom):
                named = node.module == 'flask_cors'
            elif isinstance(node, ast.Import):
                named = any(a.name == 'flask_cors' for a in node.names)
            else:
                continue
            if named:
                answering.add(name)
    assert answering == {'main.py'}
