"""Static AST + source checks that guard the taskbar-restore mount recovery fix.

Bug context
-----------
When Nunba's main window was restored from the Windows TASKBAR (click
taskbar button after minimize), WebView2 stayed paint-dead because pywebview
does NOT fire its ``shown`` event on native Windows SW_RESTORE — that event
only fires when ``.show()`` is called from Python. Tray "Show" went through
``window.show()`` + ``window.restore()`` and so triggered the existing
``_ensure_react_mounted`` recovery path; taskbar clicks did not.

The fix (in app.py) extracts the mount-recovery body into a reusable closure
``_force_remount_and_paint`` and adds a Windows-only watchdog thread that
polls ``IsIconic`` / ``IsWindowVisible`` and invokes the same closure on
iconic→non-iconic transitions.

These tests are STATIC (AST + source grep) so they run in any environment
without touching pywebview / WebView2. They guard against regression of the
three load-bearing properties of the fix:

1. Gate 4 (no parallel paths) — ``_force_remount_and_paint`` is defined
   exactly once in app.py.
2. Gate 2 (stricter mount check) — the mount-state JS contains BOTH
   ``children.length`` AND ``getBoundingClientRect`` so paint-dead states
   (root has children but renders at 0 height) are detected, not
   false-positived as "mounted".
3. Gate 7 (Windows-gated watchdog) — a daemon thread literally named
   ``taskbar-restore-watchdog`` is started inside a ``sys.platform ==
   'win32'`` branch in app.py.
"""
from __future__ import annotations

import ast
import ctypes
import logging
import os
import re
import socket
import textwrap
import threading
import types
from unittest import mock

import pytest

APP_PY = os.path.abspath(
    os.path.join(os.path.dirname(__file__), os.pardir, 'app.py')
)


# ─────────────────────────────────────────────────────────────────────────
# Shared fixtures — parsed once per session for speed
# ─────────────────────────────────────────────────────────────────────────

@pytest.fixture(scope='module')
def app_source() -> str:
    with open(APP_PY, encoding='utf-8') as fh:
        return fh.read()


@pytest.fixture(scope='module')
def app_ast(app_source: str) -> ast.AST:
    return ast.parse(app_source, filename=APP_PY)


def _all_function_names(tree: ast.AST) -> list[str]:
    """Return names of every FunctionDef / AsyncFunctionDef in the tree
    (including nested closures)."""
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(node.name)
    return names


def _all_string_constants(tree: ast.AST) -> list[str]:
    """Return every string literal (ast.Constant of str) in the tree.
    We concatenate multi-line string literals implicitly because each
    ast.Constant captures one logical string per node."""
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append(node.value)
    return out


# ─────────────────────────────────────────────────────────────────────────
# Test 1 — Gate 4: _force_remount_and_paint defined exactly once
# ─────────────────────────────────────────────────────────────────────────

def test_force_remount_and_paint_defined_exactly_once(app_ast: ast.AST) -> None:
    """No parallel paths: the recovery body must live in ONE function."""
    names = _all_function_names(app_ast)
    count = names.count('_force_remount_and_paint')
    assert count == 1, (
        f"Expected exactly 1 definition of _force_remount_and_paint in "
        f"app.py (found {count}). Parallel recovery paths drift — Gate 4."
    )


def test_force_remount_and_paint_is_invoked(app_source: str) -> None:
    """The extracted helper must actually be called — otherwise the
    refactor is dead code."""
    # Either direct call or thread target.
    direct = re.search(r'\b_force_remount_and_paint\s*\(', app_source)
    as_target = re.search(
        r'target\s*=\s*_force_remount_and_paint', app_source
    )
    assert direct or as_target, (
        "_force_remount_and_paint is defined but never invoked — "
        "the mount-recovery path is dead."
    )


# ─────────────────────────────────────────────────────────────────────────
# Test 2 — Gate 2: stricter paint-dead mount check
# ─────────────────────────────────────────────────────────────────────────

def test_mount_check_js_uses_both_children_and_bounding_rect(
    app_ast: ast.AST,
) -> None:
    """The mount-check JS must inspect BOTH ``children.length`` AND
    ``getBoundingClientRect`` so a paint-dead state (root has children
    but height==0) is not a false positive.

    We walk every string constant in app.py. At least one string must
    contain both substrings — that's the paint-dead-aware check."""
    strings = _all_string_constants(app_ast)
    joined_has_both = [
        s for s in strings
        if 'children.length' in s and 'getBoundingClientRect' in s
    ]
    assert joined_has_both, (
        "No single string constant in app.py combines 'children.length' "
        "and 'getBoundingClientRect'. The stricter paint-dead check "
        "required by Gate 2 is missing."
    )


def test_paint_dead_state_literal_present(app_source: str) -> None:
    """When the stricter check detects children but zero height, it
    returns the string 'paint_dead' so the caller can treat it as a
    failure (reload path). Assert the literal appears in source."""
    assert "'paint_dead'" in app_source or '"paint_dead"' in app_source, (
        "The 'paint_dead' state literal is missing from app.py — the "
        "stricter mount check cannot signal the paint-dead condition."
    )


# ─────────────────────────────────────────────────────────────────────────
# Test 3 — Gate 7: Windows-only watchdog thread
# ─────────────────────────────────────────────────────────────────────────

def test_taskbar_restore_watchdog_thread_name_present(
    app_source: str,
) -> None:
    """The daemon thread must be literally named 'taskbar-restore-watchdog'
    so operators can find it in thread dumps."""
    assert 'taskbar-restore-watchdog' in app_source, (
        "Thread name literal 'taskbar-restore-watchdog' is missing — "
        "the watchdog cannot be identified in thread dumps."
    )


def _find_all(src: str, needle: str) -> list[int]:
    """Return all offsets where `needle` appears in `src`."""
    out: list[int] = []
    start = 0
    while True:
        i = src.find(needle, start)
        if i < 0:
            break
        out.append(i)
        start = i + 1
    return out


def test_taskbar_restore_watchdog_is_started_on_windows(
    app_source: str,
) -> None:
    """Grep-style assertion: the literal 'taskbar-restore-watchdog' must
    appear as a ``name=`` kwarg to a ``Thread(target=...)`` construction
    that is followed by ``.start()``, AND the whole block must live inside
    a ``sys.platform == 'win32'`` guard (Gate 7).

    The literal may legitimately appear in surrounding comments too, so
    we scan every occurrence and require AT LEAST ONE to satisfy the
    Thread(target=…) + .start() + win32 guard conditions together."""
    occurrences = _find_all(app_source, 'taskbar-restore-watchdog')
    assert occurrences, (
        "Thread name literal 'taskbar-restore-watchdog' missing."
    )

    any_match = False
    for idx in occurrences:
        # Check Thread(target=… within ~600 chars before this occurrence.
        pre = app_source[max(0, idx - 600):idx + 100]
        if not re.search(r'Thread\s*\(\s*\n?\s*target\s*=', pre):
            continue

        # Check .start() within ~500 chars after this occurrence.
        post = app_source[idx:idx + 500]
        if '.start()' not in post:
            continue

        # Check sys.platform == 'win32' guard within ~6000 chars before
        # (the watchdog's inner closure body is ~4k chars on its own, so
        # the guard-to-literal distance is several thousand chars).
        guard_pre = app_source[max(0, idx - 6000):idx]
        has_guard = (
            "sys.platform == 'win32'" in guard_pre
            or 'sys.platform == "win32"' in guard_pre
        )
        if not has_guard:
            continue

        any_match = True
        break

    assert any_match, (
        "No occurrence of 'taskbar-restore-watchdog' satisfies all three "
        "conditions together: Thread(target=…) within 600 chars before, "
        ".start() within 500 chars after, sys.platform == 'win32' guard "
        "within 2500 chars before. Watchdog wiring or platform gate is "
        "incorrect (Gate 4 / Gate 7)."
    )


def test_watchdog_uses_isiconic_or_iswindowvisible(
    app_source: str,
) -> None:
    """The watchdog detects taskbar restore by polling native Win32 API
    (IsIconic + IsWindowVisible). Assert at least IsIconic is referenced
    (the critical one — iconic→non-iconic transition signals restore)."""
    assert 'IsIconic' in app_source, (
        "IsIconic Win32 API call missing — the watchdog cannot detect "
        "iconic→non-iconic (minimize→restore) transitions."
    )


# ─────────────────────────────────────────────────────────────────────────
# Test 4 — Auto-start wake: recovery must call show()+restore() before JS
# ─────────────────────────────────────────────────────────────────────────

def test_force_remount_calls_show_and_restore_before_evaluate_js(
    app_source: str,
) -> None:
    """The recovery body must call both ``_window.show()`` and
    ``_window.restore()`` BEFORE the first ``evaluate_js`` call. This is
    the same action ``desktop/tray_handler.py:_on_restore`` performs —
    the only path that has historically rendered content reliably after
    an auto-start hidden→visible transition.

    Captured 2026-05-07 (--background boot at 17:32:31, gui_app.log):
      17:32:59  bg_shown evaluate_js → rootChildren=1, opacity:1
                (React mounted in DOM)
      17:33:00  watchdog hidden→visible fires
      17:33:20  connectivity_inject → 'Main window failed to start'
      17:33:21  watchdog evaluate_js → 'Main window failed to start'
      17:44:03  user clicks tray ('Restore selected from system tray')
                — the ONLY action is window.show() + window.restore() —
                content paints immediately

    Without these calls the WebView2 compositor stays suspended even
    after pywebview's `shown` event fires, leaving the user staring at
    a black window until they manually click the tray.
    """
    fn_start = app_source.find('def _force_remount_and_paint')
    assert fn_start >= 0, "_force_remount_and_paint not found in app.py"

    # The closure ends where the next sibling block starts. Recognized
    # markers: the `if start_hidden:` block that follows it, or the
    # `# Defensive: if the installed pywebview exposes` comment block,
    # whichever comes first.
    end_markers = [
        '\n        # In background mode, run mount recovery',
        '\n        if start_hidden:',
        '\n        # Defensive: if the installed pywebview',
    ]
    fn_end = len(app_source)
    for marker in end_markers:
        idx = app_source.find(marker, fn_start)
        if idx > 0:
            fn_end = min(fn_end, idx)
    body = app_source[fn_start:fn_end]

    show_pos = body.find('_window.show()')
    restore_pos = body.find('_window.restore()')
    # Match the actual call site `_window.evaluate_js(` so docstring /
    # comment mentions of "evaluate_js" don't false-positive the order
    # check.
    eval_pos = body.find('_window.evaluate_js(')

    assert show_pos > 0, (
        "_force_remount_and_paint missing _window.show() — the WebView2 "
        "compositor cannot be woken by the canonical recovery path. The "
        "tray 'Show' menu (desktop/tray_handler.py:_on_restore) is the "
        "ONLY path that paints reliably after auto-start hidden→visible; "
        "its sole action is show()+restore(). Mirror it here or the "
        "auto-start black-screen regression returns."
    )
    assert restore_pos > 0, (
        "_force_remount_and_paint missing _window.restore() — wake is "
        "incomplete (tray 'Show' calls both show() and restore())."
    )

    if eval_pos > 0:
        assert show_pos < eval_pos, (
            "_window.show() must be called BEFORE the first evaluate_js. "
            "The compositor must be awake before any JS query, otherwise "
            "evaluate_js raises 'Main window failed to start' and the "
            "recovery's mount-check returns None for all 3 retries."
        )
        assert restore_pos < eval_pos, (
            "_window.restore() must be called BEFORE the first "
            "evaluate_js (same compositor-wake reason as show())."
        )


# ─────────────────────────────────────────────────────────────────────────
# Test 7 — #197 (owner 12-08 "black. The WebView isn't painting"): a
# restore repaints the page.  Runs the real _force_remount_and_paint body
# against a fake pywebview window and a fake Win32 user32.
# ─────────────────────────────────────────────────────────────────────────

def _the_page_engine_runs(script: str) -> bool:
    """True when a script survives what the page's JS engine does to it.

    pywebview runs evaluate_js as eval(script), so a ``//`` note with no
    newline after it comments out the rest of the script (the live
    SyntaxError 'Unexpected end of input', gui_app.log 2026-12-07 10:13:38).
    """
    pairs = {')': '(', ']': '[', '}': '{'}
    stack: list[str] = []
    i, n = 0, len(script)
    while i < n:
        c = script[i]
        if c in '\'"':
            i += 1
            while i < n and script[i] != c:
                i += 2 if script[i] == '\\' else 1
        elif script.startswith('//', i):
            nl = script.find('\n', i)
            i = n if nl < 0 else nl
            continue
        elif c in '([{':
            stack.append(c)
        elif c in ')]}':
            if not stack or stack.pop() != pairs[c]:
                return False
        i += 1
    return not stack


class _Page:
    """pywebview window whose page answers the probe when it can run it."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.scripts: list[str] = []

    def show(self) -> None:
        self.calls.append('show')

    def restore(self) -> None:
        self.calls.append('restore')

    def get_current_url(self) -> str:
        return 'http://localhost/local'

    def load_url(self, url: str) -> None:
        self.calls.append('load_url')

    def evaluate_js(self, script: str):
        self.scripts.append(script)
        if not _the_page_engine_runs(script):
            raise RuntimeError('SyntaxError: Unexpected end of input')
        if '_reactMounted' in script:
            self.calls.append('probe')
            return 'mounted'
        self.calls.append('repaint')
        return None


# (left, top, right, bottom), physical px, as _FakeUser32 keeps a rect.
_WORK_AREA = (0, 0, 2560, 1368)  # the owner's monitor
_DOCK = (1851, 0, 2560, 1368)  # 709x1368, what the startup snap took on it


def _after_a_maximise(rect):
    """The rect a maximise -> normal cycle leaves today: 22 px narrower and
    11 px shorter, left edge kept (GEOMETRY 12-08 17:15:43, 17:17:05)."""
    left, top, right, bottom = rect
    return (left, top, right - 22, bottom - 11)


def _desktop(rect=_DOCK, **state):
    from tests.test_window_geometry_unification import _FakeUser32

    return _FakeUser32(rect=rect, work_area=_WORK_AREA, **state)


def _sizes(desktop):
    """(width, height) of every SetWindowPos, in order."""
    return [call[3] for call in desktop.named('SetWindowPos')]


def _restore_once(desktop, nudge_lock=None, right_dock=True):
    """Run the real _force_remount_and_paint once, as a restore does."""
    from desktop import win32_chrome

    with open(APP_PY, encoding='utf-8') as fh:
        src = fh.read().replace('\r\n', '\n')
    start = src.index('        def _force_remount_and_paint(')
    end = src.index('\n        # In background mode, run mount recovery', start)
    page = _Page()
    loaded = [False]
    if nudge_lock is None:
        nudge_lock = threading.Lock()
    listener = socket.socket()  # the Flask readiness wait connects here
    listener.bind(('127.0.0.1', 0))
    listener.listen(4)
    ns = {
        'args': types.SimpleNamespace(port=listener.getsockname()[1]),
        '_window': page,
        '_page_loaded_ok': loaded,
        '_paint_nudge_lock': nudge_lock,
        'position_info': {'right_dock': right_dock},
        '_resolve_hwnd': lambda window: 4242,
        '_trace': lambda msg: None,
        'logger': logging.getLogger('test_background_mount_recovery'),
        'sys': types.SimpleNamespace(platform='win32'),
        'time': types.SimpleNamespace(sleep=lambda seconds: None),
    }
    on_windows = types.SimpleNamespace(platform='win32')
    try:
        exec(textwrap.dedent(src[start:end]), ns)
        with mock.patch.object(ctypes, 'windll',
                               types.SimpleNamespace(user32=desktop.user32),
                               create=True), \
                mock.patch.object(win32_chrome, 'user32', desktop.user32,
                                  create=True), \
                mock.patch.object(win32_chrome, 'sys', on_windows):
            ns['_force_remount_and_paint']('events_restored')
    finally:
        listener.close()
    return page, loaded


def test_a_restore_after_a_maximise_snaps_to_the_right_dock() -> None:
    """Owner 12-08: "Ideally it shd snap to grid on top right and bottom in
    restored portrait mode"."""
    desktop = _desktop(rect=_after_a_maximise(_DOCK))
    page, loaded = _restore_once(desktop)
    assert desktop.rect == _DOCK, (
        "a restored window must sit on the work area's right edge, top to "
        "bottom, at the startup dock width")
    assert _sizes(desktop) == [(709, 1368)], (
        "the snap changed the rect, which re-bounds the WebView; no nudge")
    assert loaded == [True], (
        "the mount probe must be a script the page's engine can run")
    assert 'repaint' in page.calls
    assert 'load_url' not in page.calls


def test_maximise_restore_cycles_leave_the_size_unchanged() -> None:
    """Owner 12-08: "everytie we resize we shrink the width and height"."""
    desktop = _desktop()
    for _ in range(5):
        desktop.rect = _after_a_maximise(desktop.rect)
        _restore_once(desktop)
        assert desktop.rect == _DOCK


def test_a_drifted_docked_window_is_redocked() -> None:
    """Shrunk and a little off the edge, but its centre is still in the
    dock: the restore puts it back."""
    desktop = _desktop(rect=(1840, 20, 2520, 1340))
    _restore_once(desktop)
    assert desktop.rect == _DOCK


def test_a_restore_at_the_exact_dock_still_repaints() -> None:
    """A minimise -> restore keeps the rect, so the snap changes nothing and
    the WebView gets no new bounds (the black window, 12-08 17:11:26).  The
    height goes 1 physical px up and back, so it is re-bounded."""
    desktop = _desktop()
    _restore_once(desktop)
    assert _sizes(desktop)[-2:] == [(709, 1369), (709, 1368)]
    assert desktop.rect == _DOCK


def test_a_window_windows_arranged_is_not_redocked() -> None:
    """Win+Right / Snap Layouts put it there: the person chose the place."""
    half = (1280, 0, 2560, 1368)
    desktop = _desktop(rect=half, arranged=True)
    _restore_once(desktop)
    assert desktop.rect == half
    assert _sizes(desktop) == [(1280, 1369), (1280, 1368)], (
        "not re-docked, so the rect is unchanged and it still gets the nudge")


def test_a_window_moved_out_of_the_dock_is_not_redocked() -> None:
    """Moved by hand, or dragged off a maximise: its centre left the dock."""
    moved = (200, 100, 909, 1300)
    desktop = _desktop(rect=moved)
    _restore_once(desktop)
    assert desktop.rect == moved
    assert _sizes(desktop) == [(709, 1201), (709, 1200)]


def test_a_sidebar_window_is_not_snapped_but_still_repaints() -> None:
    """--sidebar is not the right dock; the startup snap skips it too."""
    desktop = _desktop(rect=(0, 0, 480, 1368))
    _restore_once(desktop, right_dock=False)
    assert _sizes(desktop) == [(480, 1369), (480, 1368)]
    assert desktop.rect == (0, 0, 480, 1368)


def test_maximised_and_minimised_windows_are_untouched() -> None:
    for desktop in (_desktop(rect=(-11, -11, 2571, 1379), zoomed=True),
                    _desktop(iconic=True)):
        _restore_once(desktop)
        assert _sizes(desktop) == []


def test_a_second_restore_while_one_snaps_leaves_the_rect_alone() -> None:
    """events_restored and taskbar_restore can overlap (gui_app.log
    2026-12-08 17:11:26.150 and .168); their size changes must not
    interleave, or the window could end 1 px taller."""
    busy = threading.Lock()
    busy.acquire()
    desktop = _desktop(rect=_after_a_maximise(_DOCK))
    _restore_once(desktop, nudge_lock=busy)
    assert _sizes(desktop) == []


def test_a_restore_never_shows_what_the_page_hides() -> None:
    """Agent.js:580 keeps #demo-section at inline opacity 0 while the hero
    shows, on purpose.  The repaint must not force any opacity."""
    page, _ = _restore_once(_desktop())
    assert 'repaint' in page.calls, "the repaint script must run"
    assert not [s for s in page.scripts if 'opacity' in s]
