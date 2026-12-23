"""The AI-control ribbon says what the AI is doing, not only that it is.

HARTOS's VLM loop sends each step's caption with its show request
(integrations/vlm/local_loop._notify_desktop_indicator, ``?text=``); the
/indicator/show route hands it to toggle_indicator, which puts it on the
ribbon's panel (RibbonIndicator.set_step).  A show request without text keeps
the last line, so the loop's bare re-arm shows never blank it.
"""
import ast
import types
from pathlib import Path

import pytest


@pytest.fixture
def iw(monkeypatch):
    mod = pytest.importorskip('desktop.indicator_window')
    steps = []
    stub = types.SimpleNamespace(show=lambda: None, hide=lambda: None,
                                 set_step=lambda text: steps.append(text),
                                 step_text='')
    monkeypatch.setattr(mod, '_indicator_window', stub)
    monkeypatch.setattr(mod, 'indicator_active', False)
    monkeypatch.setattr(mod, 'control_start_time', None)
    mod._steps = steps
    return mod


def test_a_show_with_text_puts_it_on_the_ribbon(iw):
    iw.toggle_indicator(True, text='Open Settings from the Start menu (left_click)')
    assert iw._steps == ['Open Settings from the Start menu (left_click)']


def test_a_bare_show_keeps_the_last_line(iw):
    iw.toggle_indicator(True, text='first step')
    iw.toggle_indicator(True)
    assert iw._steps == ['first step']


def test_hide_sends_no_text(iw):
    iw.toggle_indicator(True, text='step')
    iw.toggle_indicator(False, text='ignored')
    assert iw._steps == ['step']


def test_caption_is_one_line_and_bounded(iw):
    assert iw._one_line('  two\n words   here ') == 'two words here'
    cut = iw._one_line('x' * 500)
    # Read from the module, not a second copy of the number here.  The bound
    # is what the label can draw (measured against the 520 px panel), so it
    # moves when the panel does.
    assert len(cut) == iw.RIBBON_LINE_CHARS
    # The cut is marked, so a clipped caption reads as clipped rather than as
    # a sentence that just stops.  The unclipped text goes to the companion
    # window instead -- test_the_step_reaches_every_surface below.
    assert cut.endswith('…')


def test_status_reports_the_step(iw):
    iw._indicator_window.step_text = 'typing the address'
    assert iw.get_status()['step'] == 'typing the address'


def test_the_run_end_clears_the_line_and_rearms_the_first_open():
    """hide() (run end) forgets the last caption and lets the next run's
    first caption open the panel again; within a run only the FIRST caption
    opens it, so a collapse by the owner stands (the loop sends a captioned
    show before every action)."""
    mod = pytest.importorskip('desktop.indicator_window')
    ribbon = object.__new__(mod.RibbonIndicator)
    ribbon.ribbon_window = None
    ribbon.panel_window = None
    ribbon.step_label = None
    ribbon.expanded = False
    ribbon.is_animating = False
    ribbon.animation_cancelled = False
    ribbon.step_text = ''
    ribbon.step_opened_panel = False
    opened = []
    ribbon.expand_panel = lambda: opened.append(ribbon.step_text)

    ribbon.step_text = 'first'
    ribbon._apply_step()
    ribbon.expanded = False            # the owner collapsed it
    ribbon.step_text = 'second'
    ribbon._apply_step()
    assert opened == ['first']
    ribbon.hide()
    assert ribbon.step_text == '' and ribbon.step_opened_panel is False
    ribbon.step_text = 'next run'
    ribbon._apply_step()
    assert opened == ['first', 'next run']


# app.py boots the desktop app on import (tests/test_api_focus_thread_safety
# .py), so its route handlers are checked at the source, as that file does.

def _route_handler(name):
    src = (Path(__file__).resolve().parent.parent / 'app.py').read_text(
        encoding='utf-8')
    return next(n for n in ast.walk(ast.parse(src))
                if isinstance(n, ast.FunctionDef) and n.name == name)


def test_source_guard_the_show_route_passes_the_text_through():
    """/indicator/show reads ?text= and forwards it as toggle_indicator's text
    keyword; an empty query forwards None so the last line stays."""
    fn = _route_handler('show_indicator_endpoint')
    calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
             and getattr(n.func, 'attr', None) == 'toggle_indicator']
    assert calls, 'the show route no longer calls toggle_indicator'
    assert any(kw.arg == 'text' for kw in calls[0].keywords), (
        'the show route drops ?text= instead of passing it to toggle_indicator')
    reads = [n for n in ast.walk(fn) if isinstance(n, ast.Constant) and n.value == 'text']
    assert reads, 'the show route never reads the text query parameter'


def test_source_guard_indicator_routes_are_loopback_or_token_only():
    """The ribbon is what the owner reads to know what the AI is doing, and
    HARTOS on this machine is its only caller: a LAN peer must not write its
    own words onto it or pop it open (#52), and neither may a web page the
    owner visits, whose <img src="http://127.0.0.1:5000/indicator/show?text=
    ..."> also arrives from loopback.  show and hide (they change what the
    owner sees) carry routes.auth.require_local_or_token_csrf_safe, the
    cross-origin-refusing rule; status (a read) carries the plain rule."""
    expected = {
        'show_indicator_endpoint': '_local_or_token_csrf_safe',
        'hide_indicator_endpoint': '_local_or_token_csrf_safe',
        'indicator_status_endpoint': '_local_or_token',
    }
    for name, rule in expected.items():
        fn = _route_handler(name)
        decorators = [getattr(d, 'id', None) for d in fn.decorator_list]
        assert rule in decorators, (
            f'{name} does not carry {rule}: reachable by a LAN peer or a web page')


@pytest.mark.parametrize('name', ['show_indicator_endpoint',
                                  'hide_indicator_endpoint'])
def test_source_guard_show_and_hide_report_what_the_ribbon_did(name):
    """show and hide answer with toggle_indicator's own result, never a fixed
    success: True.  On macOS no ribbon is built, and HARTOS's demonstration
    recorder (integrations.vlm.activity_stream._ribbon) reads success as "the
    owner can see the AI is in control" before it captures any input."""
    fn = _route_handler(name)
    fixed = [d for d in ast.walk(fn) if isinstance(d, ast.Dict)
             for k, v in zip(d.keys, d.values)
             if isinstance(k, ast.Constant) and k.value == 'success'
             and isinstance(v, ast.Constant) and v.value is True]
    assert not fixed, f'{name} reports success: True whatever the ribbon did'


# What show and hide answer, through Flask's test client (review of #86,
# 11 Dec).  app.py's own two handlers, compiled from its source by
# tests/test_desktop_owner_identity._route_body (importing app.py boots the
# desktop), behind their real routes.auth guard; only the ribbon module is
# stood in, and toggle_indicator answers what each test says.

@pytest.fixture
def ribbon_routes():
    """(client, answers, calls): answers[show] is what toggle_indicator(show)
    returns, calls is every (show, text) it was asked."""
    import flask

    from tests.test_desktop_owner_identity import _route_body
    answers, calls = {}, []

    def toggle_indicator(show=True, server_port=5000, text=None):
        calls.append((show, text))
        return answers[show]

    app = flask.Flask('desktop')
    for name, rule in (('show_indicator_endpoint', '/indicator/show'),
                       ('hide_indicator_endpoint', '/indicator/hide')):
        ns = _route_body(name)
        ns.update(request=flask.request, jsonify=flask.jsonify,
                  _load_indicator=lambda: None, INDICATOR_AVAILABLE=True,
                  indicator_module=types.SimpleNamespace(
                      toggle_indicator=toggle_indicator))
        app.add_url_rule(rule, name, ns[name], methods=['GET', 'OPTIONS'])
    return app.test_client(), answers, calls


def test_a_show_that_put_no_ribbon_up_answers_success_false(ribbon_routes):
    """macOS builds no ribbon (indicator_window.initialize_indicator refuses
    there), so toggle_indicator(True) answers False.  HARTOS's demonstration
    recorder reads success as "the owner can see the AI is in control"
    (activity_stream._ribbon) and must not start capturing on this answer."""
    client, answers, calls = ribbon_routes
    answers[True] = False

    resp = client.get('/indicator/show?text=Recording your steps')

    assert resp.status_code == 200
    assert resp.get_json() == {'success': False, 'status': 'not shown'}
    assert calls == [(True, 'Recording your steps')]


def test_a_show_that_put_the_ribbon_up_answers_success_true(ribbon_routes):
    client, answers, _calls = ribbon_routes
    answers[True] = True

    assert client.get('/indicator/show').get_json() == {
        'success': True, 'status': 'showing'}


@pytest.mark.parametrize('still_up,answer', [
    (False, {'success': True, 'status': 'hidden'}),
    (True, {'success': False, 'status': 'showing'}),
])
def test_hide_answers_whether_the_ribbon_went_down(ribbon_routes, still_up, answer):
    client, answers, calls = ribbon_routes
    answers[False] = still_up

    assert client.get('/indicator/hide').get_json() == answer
    assert calls == [(False, None)]


# app.py's start-up thread for the ribbon (review of #86, 21 Dec): app.py's
# own initialize_indicator, compiled from its source as above, with the
# ribbon module, the delay and the thread stood in.

@pytest.mark.parametrize('built', [True, False])
def test_the_start_up_line_says_whether_the_ribbon_was_built(built, capsys):
    from tests.test_desktop_owner_identity import _route_body
    hidden = []

    class _Thread:
        def __init__(self, target, daemon=False):
            self.target = target

        def start(self):
            self.target()

    ns = _route_body('initialize_indicator')
    ns.update(INDICATOR_AVAILABLE=True,
              time=types.SimpleNamespace(sleep=lambda s: None),
              threading=types.SimpleNamespace(Thread=_Thread),
              indicator_module=types.SimpleNamespace(
                  initialize_indicator=lambda port: built,
                  toggle_indicator=lambda show, port: hidden.append(show)))

    ns['initialize_indicator'](5000)

    said = capsys.readouterr().out
    if built:
        assert hidden == [False]
        assert 'LLM control indicator initialized and hidden' in said
    else:
        assert hidden == [], 'a ribbon that was not built was asked to hide'
        assert 'not built' in said
        assert 'initialized' not in said
