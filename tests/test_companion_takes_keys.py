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


@pytest.fixture
def desk(monkeypatch):
    holder = {}

    class _Windll:
        @property
        def user32(self):
            return holder['desk']

    monkeypatch.setattr(pu, 'IS_WINDOWS', True)
    monkeypatch.setattr(ctypes, 'windll', _Windll(), raising=False)
    monkeypatch.setattr(pu, '_keys_return_to', None)
    monkeypatch.setattr(pu, '_keys_cleared_noactivate', False)

    def make(**kw):
        holder['desk'] = _Desktop(**kw)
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
