"""
test_indicator_window.py - Tests for desktop/indicator_window.py

Tests the LLM status ribbon — the small floating indicator that shows
model loading state, active inference time, and stop button.
Each test verifies state management or UX behavior:

FT: Screen size detection fallback, RibbonIndicator state init,
    show/hide/destroy lifecycle, server URL construction,
    module-level convenience functions.
NFT: Graceful degradation without pyautogui, Tk threading constraints,
     timer accuracy, animation state machine consistency.
"""
import os
import sys
import time
from unittest.mock import MagicMock, patch

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Mock tkinter before importing the module — prevents Tk window creation in CI
tk_mock = MagicMock()
ttk_mock = MagicMock()


@pytest.fixture(autouse=True)
def mock_tkinter():
    """Mock tkinter so RibbonIndicator's `tk.Tk()` never hits a real display.

    The module-under-test already did ``import tkinter as tk`` at import
    time, so patching ``sys.modules['tkinter']`` alone doesn't affect the
    rebound name ``desktop.indicator_window.tk``. On headless Linux CI
    runners (no $DISPLAY), constructing RibbonIndicator crashed with
    ``_tkinter.TclError: no display name and no $DISPLAY environment
    variable``. Patch the module attribute directly to cover both fresh
    imports AND already-cached modules.
    """
    import desktop.indicator_window as iw_mod
    # Where pyautogui is absent (CI installs no pyautogui) get_screen_size
    # asks tk, and a bare MagicMock answers with MagicMocks: d009793's
    # min(520, screen_width - 16) then raised "'<' not supported between
    # MagicMock and int" on every OS.  A real Tk reports ints, so the mock does.
    tk_mock.Tk.return_value.winfo_screenwidth.return_value = 1920
    tk_mock.Tk.return_value.winfo_screenheight.return_value = 1080
    with patch.dict('sys.modules', {'tkinter': tk_mock, 'tkinter.ttk': ttk_mock}), \
         patch.object(iw_mod, 'tk', tk_mock):
        yield


# ============================================================
# Screen size detection
# ============================================================

class TestScreenSize:
    """get_screen_size() determines ribbon positioning — wrong = off-screen."""

    def test_uses_pyautogui_when_available(self):
        mock_pyautogui = MagicMock()
        mock_pyautogui.size.return_value = (2560, 1440)
        with patch.dict('sys.modules', {'pyautogui': mock_pyautogui}), \
             patch('desktop.indicator_window.PYAUTOGUI_AVAILABLE', True), \
             patch('desktop.indicator_window.pyautogui', mock_pyautogui):
            from desktop.indicator_window import get_screen_size
            w, h = get_screen_size()
        assert w == 2560
        assert h == 1440

    def test_fallback_to_default_on_error(self):
        """If both pyautogui and tkinter fail, return 1920x1080 — sane default."""
        with patch('desktop.indicator_window.PYAUTOGUI_AVAILABLE', False):
            from desktop.indicator_window import get_screen_size
            # tk.Tk() is mocked and may raise
            with patch('desktop.indicator_window.tk.Tk', side_effect=Exception("no display")):
                w, h = get_screen_size()
        assert w == 1920
        assert h == 1080


# ============================================================
# RibbonIndicator state management
# ============================================================

class TestRibbonIndicatorInit:
    """RibbonIndicator init — sets up state for the floating ribbon."""

    def test_default_port(self):
        from desktop.indicator_window import RibbonIndicator
        ribbon = RibbonIndicator.__new__(RibbonIndicator)
        ribbon.__init__(server_port=5000)
        assert ribbon.server_port == 5000
        assert 'localhost:5000' in ribbon.server_url

    def test_custom_port(self):
        from desktop.indicator_window import RibbonIndicator
        ribbon = RibbonIndicator.__new__(RibbonIndicator)
        ribbon.__init__(server_port=8080)
        assert ribbon.server_port == 8080
        assert '8080' in ribbon.server_url

    def test_initial_state_not_expanded(self):
        """Ribbon starts collapsed — expands on hover or click."""
        from desktop.indicator_window import RibbonIndicator
        ribbon = RibbonIndicator.__new__(RibbonIndicator)
        ribbon.__init__()
        assert ribbon.expanded is False
        assert ribbon.is_animating is False
        assert ribbon.is_hovering is False

    def test_start_time_is_set(self):
        """Timer display shows elapsed time since indicator appeared."""
        from desktop.indicator_window import RibbonIndicator
        before = time.time()
        ribbon = RibbonIndicator.__new__(RibbonIndicator)
        ribbon.__init__()
        assert ribbon.start_time >= before


# ============================================================
# Module-level functions — called by app.py
# ============================================================

class TestModuleFunctions:
    """Convenience functions called from app.py lifecycle."""

    def test_get_status_returns_dict(self):
        from desktop.indicator_window import get_status
        result = get_status()
        assert isinstance(result, dict)

    def test_is_indicator_visible_returns_bool(self):
        from desktop.indicator_window import is_indicator_visible
        result = is_indicator_visible()
        assert isinstance(result, bool)

    def test_hide_indicator_no_crash_when_none(self):
        """Called on app shutdown — must not crash even if never initialized."""
        import desktop.indicator_window as iw
        old = iw.indicator_window
        iw.indicator_window = None
        from desktop.indicator_window import hide_indicator
        hide_indicator()  # Must not raise
        iw.indicator_window = old

    def test_initialize_indicator_returns_bool(self):
        """initialize_indicator returns True on success, False on error."""
        from desktop.indicator_window import initialize_indicator
        # May fail due to mocked Tk — the important thing is it returns bool
        result = initialize_indicator(server_port=9090)
        assert isinstance(result, bool)


# ── the ribbon is not built just to be hidden, and never off the main thread on macOS ──
#
# CI, macOS (tests/test_flask_routes.py::TestIndicatorStop): GET /indicator/stop
# calls toggle_indicator(False); with no ribbon yet that built one on a
# background thread (initialize_indicator -> create_window -> Tk), and macOS Tk
# off the main thread aborts the whole process ("Fatal Python error: Aborted",
# create_ribbon_tab in the stack).  initialize_indicator refuses macOS itself,
# for every caller; app.py and main.py keep no copy of that rule.

class TestRibbonBuild:
    def test_a_hide_request_builds_no_window(self):
        import desktop.indicator_window as iw
        with patch.object(iw, '_indicator_window', None), \
                patch.object(iw, 'indicator_active', False), \
                patch.object(iw, 'initialize_indicator') as init:
            assert iw.toggle_indicator(False) is False
        init.assert_not_called()

    def test_a_show_request_still_builds_it(self):
        import desktop.indicator_window as iw
        ribbon = MagicMock()

        def _built(*_a, **_k):
            iw._indicator_window = ribbon
            return True

        with patch.object(iw, '_indicator_window', None), \
                patch.object(iw, 'indicator_active', False), \
                patch.object(iw, 'initialize_indicator', side_effect=_built) as init:
            iw.toggle_indicator(True)
        init.assert_called_once()
        ribbon.show.assert_called_once()

    def test_macos_never_builds_the_ribbon_on_a_background_thread(self):
        import desktop.indicator_window as iw
        with patch.object(iw.sys, 'platform', 'darwin'), \
                patch.object(iw, '_window_thread', None), \
                patch.object(iw.threading, 'Thread') as thread:
            assert iw.initialize_indicator() is False
        thread.assert_not_called()

    @pytest.mark.parametrize('path,func', [
        ('app.py', 'initialize_indicator'),
        ('app.py', '_load_indicator'),
        ('main.py', 'initialize_indicator_window'),
    ])
    def test_source_guard_callers_keep_no_macos_copy(self, path, func):
        """The macOS refusal lives in indicator_window.initialize_indicator
        only; a caller-side copy drifts from it (review of #86)."""
        import ast
        with open(os.path.join(PROJECT_ROOT, path), encoding='utf-8') as fh:
            tree = ast.parse(fh.read())
        found = [n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name == func]
        assert found, f'{path} has no top-level {func}'
        consts = [c.value for c in ast.walk(found[0])
                  if isinstance(c, ast.Constant) and isinstance(c.value, str)]
        assert 'darwin' not in consts
