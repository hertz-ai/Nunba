"""The floating window takes the person's keys while they type in it, and
gives them back (owner 2026-11-29: "not able to inline type answers within
the floating window of nunba desktop ... despite cursor blinks").

Measured live the same day: the companion window ('Nanba') carries exstyle
0x8090088, WS_EX_NOACTIVATE + WS_EX_LAYERED among them, so a click gives the
field a caret while the window never becomes the foreground window and every
key goes to the app the person came from.

Real: platform_utils.set_window_takes_keys / set_window_floating_presence /
_set_exstyle_bits, main_page_presence.CompanionPresenceApplier.  Faked: user32
(a desktop with a foreground window and window styles), so these run on any
OS.  The live proof is on the installed build, three surfaces (typed answer,
credential field, input bar), before and after.

    python -m pytest tests/test_companion_takes_keys.py -q
"""
import ast
import ctypes
import queue
import sys
import textwrap
import threading
import time
import types
from pathlib import Path

import pytest

from desktop import platform_utils as pu

COMPANION, CHROME, VSCODE = 0x1001, 0x2002, 0x3003
LAYERED, NOACTIVATE = 0x00080000, 0x08000000
FRAMECHANGED = 0x0020
LIVE_STYLE = 0x08090088          # measured on the live companion window


def _v(h):
    return h.value if hasattr(h, 'value') else int(h)


class _Desktop:
    """user32 as these calls see it.  ``refuses_while_noactivate``: Windows'
    foreground lock refuses SetForegroundWindow on our window while it still
    carries NOACTIVATE (the case stage 2 exists for)."""

    def __init__(self, front=CHROME, refuses_while_noactivate=False,
                 dead=()):
        self.front = front
        self.styles = {COMPANION: LIVE_STYLE}
        self.refuses = refuses_while_noactivate
        self.dead = set(dead)
        self.calls = []

    def GetForegroundWindow(self):
        return self.front

    def SetForegroundWindow(self, h):
        h = _v(h)
        self.calls.append(('SetForegroundWindow', h))
        if h == COMPANION and self.refuses and self.styles[COMPANION] & NOACTIVATE:
            return 0
        self.front = h
        return 1

    def GetWindowLongW(self, h, idx):
        return self.styles[_v(h)]

    def SetWindowLongW(self, h, idx, style):
        self.calls.append(('SetWindowLongW', _v(h), style))
        self.styles[_v(h)] = style
        return 1

    def SetWindowPos(self, h, after, x, y, cx, cy, flags):
        self.calls.append(('SetWindowPos', _v(h), flags))
        return 1

    def IsWindow(self, h):
        return _v(h) not in self.dead

    def GetWindowThreadProcessId(self, h, pid):
        return 0                    # no thread here owns the window


def _win32_chrome_flags():
    """desktop.win32_chrome as set_window_takes_keys uses it: its SWP_*
    flags, read from its own source.  The module itself imports only on
    Windows (it builds a ctypes.WINFUNCTYPE at import), so without this the
    takes failed with AttributeError on CI's macOS and ubuntu (the #92 run)
    although the desktop they run against is faked here."""
    source = (Path(pu.__file__).with_name('win32_chrome.py')).read_text(encoding='utf-8')
    module = types.ModuleType('desktop.win32_chrome')
    for node in ast.parse(source).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.startswith('SWP_')):
            setattr(module, node.targets[0].id, ast.literal_eval(node.value))
    return module


@pytest.fixture
def desk(monkeypatch):
    holder = {}
    # Only where win32_chrome cannot import at all.  On Windows the real
    # module is used, so a real error in it still fails these tests.
    if not hasattr(ctypes, 'WINFUNCTYPE'):
        monkeypatch.setitem(sys.modules, 'desktop.win32_chrome', _win32_chrome_flags())

    class _Windll:
        @property
        def user32(self):
            return holder['desk']

    monkeypatch.setattr(pu, 'IS_WINDOWS', True)
    monkeypatch.setattr(ctypes, 'windll', _Windll(), raising=False)
    monkeypatch.setattr(pu, '_keys_return_to', None)
    monkeypatch.setattr(pu, '_keys_cleared_noactivate', False)

    def make(cls=None, **kw):
        holder['desk'] = (cls or _Desktop)(**kw)
        return holder['desk']
    return make


def _style_writes(d):
    return [c for c in d.calls if c[0] == 'SetWindowLongW']


def test_stage_1_brings_the_window_forward_and_leaves_its_style_alone(desk):
    d = desk()
    assert pu.set_window_takes_keys(COMPANION, True) is True
    assert d.front == COMPANION
    assert _style_writes(d) == []
    assert d.styles[COMPANION] == LIVE_STYLE


def test_stage_2_clears_noactivate_alone_and_keeps_the_glass(desk):
    d = desk(refuses_while_noactivate=True)
    assert pu.set_window_takes_keys(COMPANION, True) is True
    assert d.front == COMPANION
    style = d.styles[COMPANION]
    assert not style & NOACTIVATE
    assert style & LAYERED, 'the glass (WS_EX_LAYERED) was cleared'
    assert style | NOACTIVATE == LIVE_STYLE, 'a bit other than NOACTIVATE changed'
    assert any(c[0] == 'SetWindowPos' and c[2] & FRAMECHANGED for c in d.calls)


def test_release_after_stage_2_sets_noactivate_again_and_gives_the_keys_back(desk):
    d = desk(refuses_while_noactivate=True)
    pu.set_window_takes_keys(COMPANION, True)
    assert pu.set_window_takes_keys(COMPANION, False) is True
    assert d.styles[COMPANION] == LIVE_STYLE
    assert d.front == CHROME


def test_release_after_stage_1_gives_the_keys_back_without_a_style_write(desk):
    d = desk()
    pu.set_window_takes_keys(COMPANION, True)
    pu.set_window_takes_keys(COMPANION, False)
    assert d.front == CHROME
    assert _style_writes(d) == []


def test_release_never_pulls_the_person_out_of_the_app_they_moved_to(desk):
    """Take in Chrome, then the person clicks into VS Code: the release must
    not yank them back to Chrome (that is what NOACTIVATE exists to stop)."""
    d = desk(refuses_while_noactivate=True)
    pu.set_window_takes_keys(COMPANION, True)
    d.front = VSCODE
    pu.set_window_takes_keys(COMPANION, False)
    assert d.front == VSCODE
    assert d.styles[COMPANION] & NOACTIVATE, 'NOACTIVATE not restored'


def test_a_second_take_keeps_the_first_app_to_give_the_keys_back_to(desk):
    """Tabbing to the next field asks again while the window is in front; the
    window to return to stays Chrome, never the floating window itself."""
    d = desk()
    pu.set_window_takes_keys(COMPANION, True)
    pu.set_window_takes_keys(COMPANION, True)
    pu.set_window_takes_keys(COMPANION, False)
    assert d.front == CHROME


def test_a_closed_app_is_not_given_the_keys(desk):
    d = desk(dead={CHROME})
    pu.set_window_takes_keys(COMPANION, True)
    calls_before = len(d.calls)
    pu.set_window_takes_keys(COMPANION, False)
    assert ('SetForegroundWindow', CHROME) not in d.calls[calls_before:]


def test_a_release_with_nothing_taken_moves_nothing(desk):
    d = desk(front=VSCODE)
    assert pu.set_window_takes_keys(COMPANION, False) is True
    assert d.front == VSCODE and d.calls == []


def test_off_windows_it_does_nothing(monkeypatch):
    monkeypatch.setattr(pu, 'IS_WINDOWS', False)
    assert pu.set_window_takes_keys(COMPANION, True) is False


def test_floating_presence_goes_through_the_one_writer(desk):
    d = desk()
    d.styles[COMPANION] = 0x00010088
    pu.set_window_floating_presence(COMPANION, True)
    assert d.styles[COMPANION] == 0x00010088 | LAYERED | NOACTIVATE
    pu.set_window_floating_presence(COMPANION, False)
    assert d.styles[COMPANION] == 0x00010088


def test_one_style_writer_for_the_floating_bits():
    """set_window_floating_presence and set_window_takes_keys write the
    style only through _set_exstyle_bits: no second GetWindowLongW /
    SetWindowLongW pair for these bits (glass.py's one-writer rule)."""
    tree = ast.parse(Path(pu.__file__).read_text(encoding='utf-8'))
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef) and fn.name in (
                'set_window_floating_presence', 'set_window_takes_keys'):
            src = ast.unparse(fn)
            assert 'SetWindowLongW' not in src, fn.name
            assert '_set_exstyle_bits' in src, fn.name


# ── the gate gives the keys back on every hide, never before a show ──────

class _Window:
    def __init__(self):
        self.calls = []

    def show(self):
        self.calls.append('show')

    def hide(self):
        self.calls.append('hide')


def _gate():
    from desktop.main_page_presence import CompanionPresenceApplier, MainPagePresence
    presence, window, released = MainPagePresence(), _Window(), []
    gate = CompanionPresenceApplier(
        presence, window, lambda s: None, lambda: None, platform='win32',
        release_keys=lambda: released.append(window.calls[-1]))
    return presence, window, gate, released


def test_every_hide_gives_the_keys_back():
    presence, window, gate, released = _gate()
    presence.report(False)
    gate.request('shown')
    gate.request('hidden')
    presence.report(False)
    gate.request('shown')
    presence.report(True)          # the main page came to the front: hidden
    assert released and set(released) == {'hide'}
    assert len(released) == window.calls.count('hide')


def test_a_show_or_a_resend_never_takes_the_keys_away_from_someone_typing():
    presence, window, gate, released = _gate()
    presence.report(False)      # re-applies the starting 'hidden': that hide
    released.clear()            # gives the keys back, as every hide does
    gate.request('shown')
    gate.request('shown', {'x': 0, 'y': 0, 'w': 10, 'h': 10})   # resize re-send
    gate.request('orb', {'x': 0, 'y': 0, 'w': 10, 'h': 10})
    assert released == []
    assert 'hide' not in window.calls[-3:]


def test_why_the_reset_is_on_hide_not_before_show(desk):
    """The page re-sends 'shown' on resize and pywebviewready, and the gate
    calls show() for each.  A reset before show would set NOACTIVATE back
    and hand the foreground away from someone typing in the window; on hide
    it cannot.  Real gate + real set_window_takes_keys on a fake desktop."""
    from desktop.main_page_presence import CompanionPresenceApplier, MainPagePresence
    d = desk(refuses_while_noactivate=True)
    presence, window = MainPagePresence(), _Window()
    gate = CompanionPresenceApplier(
        presence, window, lambda s: None, lambda: None, platform='win32',
        release_keys=lambda: pu.set_window_takes_keys(COMPANION, False))
    presence.report(False)
    gate.request('shown')
    assert pu.set_window_takes_keys(COMPANION, True) is True    # typing starts
    for _ in range(3):                                           # resize re-sends
        gate.request('shown', {'x': 0, 'y': 0, 'w': 220, 'h': 310})
    assert d.front == COMPANION, 'a re-sent show took the keys from the person'
    assert not d.styles[COMPANION] & NOACTIVATE
    gate.request('hidden')
    assert d.front == CHROME and d.styles[COMPANION] == LIVE_STYLE


def test_a_release_that_fails_does_not_stop_the_hide(caplog):
    from desktop.main_page_presence import CompanionPresenceApplier, MainPagePresence

    def boom():
        raise RuntimeError('no handle')
    presence, window = MainPagePresence(), _Window()
    gate = CompanionPresenceApplier(presence, window, lambda s: None,
                                    lambda: None, platform='win32',
                                    release_keys=boom)
    gate.request('hidden')
    assert window.calls == ['hide']
    assert 'keys not given back on hide' in caplog.text


def test_source_guard_app_wires_the_keys():
    src = (Path(pu.__file__).resolve().parents[1] / 'app.py').read_text(encoding='utf-8')
    assert 'def on_companion_keys(self, take=False):' in src
    assert 'release_keys=_companion_release_keys' in src


# ── the window's own thread never waits for the keys lock (rv_keys F1) ───

class _DesktopWithUiThread(_Desktop):
    """The companion window owned by a UI thread that answers its messages
    one at a time.  A style write from any other thread waits for that
    thread to answer, as SetWindowLongW's WM_STYLECHANGING/WM_STYLECHANGED
    do; a write that waits longer than 3 s is recorded as a stall."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.jobs = queue.Queue()
        self.stalled = []
        self.writing = threading.Event()
        started = threading.Event()

        def pump():
            self.ui_thread = threading.get_native_id()
            started.set()
            while True:
                job = self.jobs.get()
                if job is None:
                    return
                job()
        self.ui = threading.Thread(target=pump, name='fake-ui', daemon=True)
        self.ui.start()
        started.wait(2)

    def stop(self):
        self.jobs.put(None)
        self.ui.join(5)

    def GetWindowThreadProcessId(self, h, pid):
        return self.ui_thread if _v(h) == COMPANION else 0

    def SetWindowLongW(self, h, idx, style):
        if threading.get_native_id() == self.ui_thread:
            return super().SetWindowLongW(h, idx, style)
        self.writing.set()
        done, out = threading.Event(), []

        def answer():
            out.append(_Desktop.SetWindowLongW(self, h, idx, style))
            done.set()
        self.jobs.put(answer)
        if not done.wait(3):
            self.stalled.append(style)
            return 0
        return out[0]


def _settles(check, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return check()


def test_a_hide_on_the_window_thread_during_a_take_does_not_hang(desk, caplog):
    """rv_keys F1, the model it reproduced: a take on a js_api thread holds
    the keys lock while its style write waits for the UI thread; the UI
    thread, in a main-page reset, reaches the gate's hide and its release.
    Waiting there hung both.  Now the UI thread hands the release to a
    worker, answers the write, and the release runs after the take."""
    d = desk(cls=_DesktopWithUiThread, refuses_while_noactivate=True)
    try:
        on_ui = []
        # The UI thread is busy with the reset when the take's write arrives.
        d.jobs.put(lambda: (d.writing.wait(3),
                            on_ui.append(pu.set_window_takes_keys(COMPANION, False))))
        took = []
        typing = threading.Thread(
            target=lambda: took.append(pu.set_window_takes_keys(COMPANION, True)))
        with caplog.at_level('INFO', logger=pu.logger.name):
            typing.start()
            typing.join(10)
            assert took == [True], 'the take did not finish'
            assert d.stalled == [], 'the take waited on a UI thread stuck on the lock'
            assert on_ui == [False], 'the UI thread did not hand its release over'
            assert _settles(lambda: d.styles[COMPANION] == LIVE_STYLE and d.front == CHROME), \
                (hex(d.styles[COMPANION]), d.front)
        assert 'finishing on a worker thread' in caplog.text
        assert 'gives the keys back (to the app they came from; NOACTIVATE set again)' in caplog.text
    finally:
        d.stop()


def test_a_release_on_any_other_thread_waits_its_turn(desk):
    """Only the window's own thread hands over.  A release from the page
    (a js_api thread) waits for the take in flight, so a take and a
    release keep their order."""
    d = desk()
    pu._keys_lock.acquire()
    done = []
    t = threading.Thread(target=lambda: done.append(pu.set_window_takes_keys(COMPANION, False)))
    try:
        t.start()
        t.join(0.3)
        assert done == [], 'a release from another thread did not wait'
        assert not [x for x in threading.enumerate() if x.name == 'floating-window-keys']
    finally:
        pu._keys_lock.release()
    t.join(5)
    assert done == [True]
    assert d.calls == []                       # nothing was taken, nothing moved


def test_a_release_that_runs_late_never_undoes_a_newer_take(desk, caplog):
    """hartos-91 on the F1 fix: the window hides mid-take, so the hide's
    release is handed to a worker; the window shows again and the person
    clicks straight into a field before that worker runs.  The late release
    must not take the keys back from the field."""
    d = desk(refuses_while_noactivate=True)
    hide = next(pu._keys_calls)                       # numbered, handed over
    assert pu.set_window_takes_keys(COMPANION, True) is True     # the new click
    with caplog.at_level('INFO', logger=pu.logger.name):
        assert pu.set_window_takes_keys(COMPANION, False, _call=hide) is False
    assert d.front == COMPANION and not d.styles[COMPANION] & NOACTIVATE
    assert 'a newer take or release already ran; this one is dropped' in caplog.text
    assert pu.set_window_takes_keys(COMPANION, False) is True     # done typing
    assert d.front == CHROME and d.styles[COMPANION] == LIVE_STYLE


def test_a_take_that_runs_late_never_undoes_a_newer_release(desk):
    """Two page calls waiting on the lock run in either order: a focusin
    that runs after the focusout the person made later takes nothing."""
    d = desk()
    late = next(pu._keys_calls)                       # still waiting on the lock
    assert pu.set_window_takes_keys(COMPANION, False) is True     # already left
    assert pu.set_window_takes_keys(COMPANION, True, _call=late) is False
    assert d.front == CHROME and d.calls == []


def test_a_take_given_back_is_logged_and_a_hide_with_nothing_taken_is_not(desk, caplog):
    d = desk(front=CHROME)
    with caplog.at_level('INFO', logger=pu.logger.name):
        pu.set_window_takes_keys(COMPANION, False)
        assert 'gives the keys back' not in caplog.text
        pu.set_window_takes_keys(COMPANION, True)
        d.front = VSCODE                          # the person moved on
        pu.set_window_takes_keys(COMPANION, False)
    assert 'gives the keys back (the person is already in another app, nothing moved)' in caplog.text


# ── app.py's two wiring sites, run as written (rv_keys F2) ───────────────

def _app_def(name):
    """One function out of app.py, nested or not, by its own source text:
    app.py cannot be imported (importing it boots the app)."""
    src = (Path(pu.__file__).resolve().parents[1] / 'app.py').read_text(encoding='utf-8')
    found = [n for n in ast.walk(ast.parse(src))
             if isinstance(n, ast.FunctionDef) and n.name == name]
    assert len(found) == 1, f'{name}: {len(found)} definitions in app.py'
    return textwrap.dedent(ast.get_source_segment(src, found[0], padded=True))


def test_app_passes_the_pages_take_through_and_releases_on_hide(monkeypatch):
    sent = []
    monkeypatch.setattr(pu, 'set_window_takes_keys',
                        lambda h, take: sent.append((h, take)) or 'answer')
    ns = {'_resolve_hwnd': lambda w: COMPANION if w == 'companion' else 0,
          '_companion_window': 'companion'}
    for name in ('on_companion_keys', '_companion_release_keys'):
        exec(compile(_app_def(name), 'app.py', 'exec'), ns)  # noqa: S102

    assert ns['on_companion_keys'](None, True) == 'answer'
    assert ns['on_companion_keys'](None, False) == 'answer'
    assert ns['on_companion_keys'](None) == 'answer'          # default: release
    ns['_companion_release_keys']()
    assert sent == [(COMPANION, True), (COMPANION, False),
                    (COMPANION, False), (COMPANION, False)]

    ns['_companion_window'] = None                             # no window yet
    assert ns['on_companion_keys'](None, True) is False
    ns['_companion_release_keys']()
    assert len(sent) == 4
