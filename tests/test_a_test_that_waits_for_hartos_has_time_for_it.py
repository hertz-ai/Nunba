"""A test that waits for HARTOS's bootstrap is given longer than the wait.

tests/conftest.py hartos_bootstrap_unfinished() waits up to BOOTSTRAP_WAIT_S
(120 s) for HARTOS to register its routes.  pytest.ini stops a test at 60 s
with the thread method, which ends the whole run, and the wait counts against
the test whose setup runs the fixture.  So a module that waits inside a
fixture or a test needs its own timeout above the wait (Sathish's review of
#112, 22 Dec).  A wait at module level runs at collection, outside any test's
timeout, and needs none (test_flask_route_registration_matrix.py).
"""
import ast
import importlib
from pathlib import Path

from tests.conftest import BOOTSTRAP_WAIT_S

TESTS = Path(__file__).resolve().parent


def _modules_that_wait_inside_a_function():
    found = []
    for path in sorted(TESTS.glob('test_*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if any(isinstance(node, ast.Call) and getattr(node.func, 'id', None)
                   == 'hartos_bootstrap_unfinished' for node in ast.walk(func)):
                found.append(path.stem)
                break
    return found


def _module_timeout(name):
    marks = getattr(importlib.import_module(f'tests.{name}'), 'pytestmark', [])
    for mark in marks if isinstance(marks, list) else [marks]:
        if mark.name == 'timeout' and mark.args:
            return mark.args[0]
    return None


def test_the_chat_api_tests_wait_inside_their_client_fixture():
    assert 'test_chat_tts_agent_api' in _modules_that_wait_inside_a_function()


def test_every_module_that_waits_inside_a_function_has_time_for_the_wait():
    short = {name: _module_timeout(name) for name in _modules_that_wait_inside_a_function()
             if (_module_timeout(name) or 0) <= BOOTSTRAP_WAIT_S}
    assert short == {}, (
        f'these modules wait up to {BOOTSTRAP_WAIT_S} s for HARTOS inside a fixture or '
        f'test but stop a test sooner (None = pytest.ini\'s 60 s): {short}')
