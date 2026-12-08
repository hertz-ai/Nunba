"""#384: the voice-failure files follow the one log-folder owner.

Live 12-08: ~/Documents/Nunba/logs/tts_kokoro.err held 96 'RuntimeError:
fail' tracebacks raised through unittest.mock from the source clone.  Tests
wrote fake failures into the owner's real file, and the fakes hid the real
cause of Kokoro's 12-06 demotion.  Four tts writers built the home path
themselves instead of asking HARTOS core.platform_paths.get_log_dir(), which
already keeps a source run under pytest off the real folder (and honours
NUNBA_LOG_DIR, and splits dev runs into logs-dev).

Every test that could write points HOME and USERPROFILE at a tmp folder
first, so a run against the old code never touches the real home either:
running red must not do the damage being fixed (rv_384d D6).
"""
from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

import pytest

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def _norm(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _is_under(path, folder) -> bool:
    path, folder = _norm(path), _norm(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _log_dir() -> str:
    from core.platform_paths import get_log_dir
    return get_log_dir()


@pytest.fixture
def tmp_home(monkeypatch, tmp_path):
    """A home of the test's own; today's expanduser('~') lands here."""
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv('NUNBA_LOG_DIR', raising=False)
    return home


def _old_logs(home) -> str:
    """The folder the four writers joined for themselves before #384."""
    return os.path.join(str(home), 'Documents', 'Nunba', 'logs')


@pytest.fixture
def no_self_heal():
    """Stand in for core.error_advice so no goal is filed and no Sentry
    report is sent (test_verified_synth_agent_dispatch.py does the same)."""
    fake = MagicMock()
    with patch.dict(sys.modules, {'core.error_advice': fake}):
        yield fake.handle_exception


# ── R1: the path getters ask the log-folder owner ─────────────────────

def test_the_backend_error_file_is_in_the_log_dir(tmp_home):
    from tts.verified_synth import _backend_err_log_path
    path = _backend_err_log_path('kokoro')
    assert _is_under(path, _log_dir()), path
    assert not _is_under(path, _old_logs(tmp_home)), path


def test_the_probe_error_file_is_in_the_log_dir(tmp_home):
    from tts._torch_probe import probe_err_path
    path = probe_err_path('kokoro')
    assert _is_under(path, _log_dir()), path
    assert not _is_under(path, _old_logs(tmp_home)), path


# ── R2: the pip log lands in the log dir ─────────────────────────────

class _Lines:
    def __init__(self, lines):
        self._lines = list(lines)

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        pass


class _FinishedPip:
    """A pip child that has already exited with ``rc`` after its output."""

    pid = 384384

    def __init__(self, lines, rc):
        self.stdout = _Lines(lines)
        self._rc = rc

    def poll(self):
        return self._rc

    def wait(self, timeout=None):
        return self._rc

    def kill(self):
        pass


class _StaticIO:
    read_bytes = 0
    write_bytes = 0


def _run_failed_pip(monkeypatch, tmp_path):
    from tts import package_installer
    site = tmp_path / 'site'
    site.mkdir()
    monkeypatch.setattr(package_installer, 'get_embed_python',
                        lambda: sys.executable)
    monkeypatch.setattr(package_installer, 'get_user_site_packages',
                        lambda: str(site))
    monkeypatch.setattr(
        package_installer.subprocess, 'Popen',
        lambda *a, **k: _FinishedPip(
            ['Collecting somepkg384\n',
             'ERROR: No matching distribution found for somepkg384\n'], 1))
    monkeypatch.setattr(package_installer, '_child_io_counters',
                        lambda pid: _StaticIO())
    ok, _msg = package_installer._run_pip(
        ['install', 'somepkg384'], timeout=30, stall_timeout=10,
        heartbeat_s=5)
    return ok


def test_the_pip_log_is_in_the_log_dir(tmp_home, monkeypatch, tmp_path,
                                       no_self_heal):
    ok = _run_failed_pip(monkeypatch, tmp_path)
    assert ok is False
    assert os.path.isfile(os.path.join(_log_dir(), 'pip_somepkg384.log'))
    assert not os.path.exists(
        os.path.join(_old_logs(tmp_home), 'pip_somepkg384.log'))


# ── R3: NUNBA_LOG_DIR moves all four ─────────────────────────────────

def test_an_operator_log_dir_moves_all_four_files(tmp_home, monkeypatch,
                                                   tmp_path, no_self_heal):
    chosen = tmp_path / 'chosen_logs'
    monkeypatch.setenv('NUNBA_LOG_DIR', str(chosen))

    from tts._torch_probe import probe_err_path
    from tts.backend_venv import _venv_log_path
    from tts.verified_synth import _backend_err_log_path

    assert _is_under(_backend_err_log_path('kokoro'), chosen)
    assert _is_under(probe_err_path('kokoro'), chosen)
    assert _is_under(_venv_log_path('kokoro'), chosen)
    assert _run_failed_pip(monkeypatch, tmp_path) is False
    assert os.path.isfile(chosen / 'pip_somepkg384.log')


# ── R4: the exact leak, run safely ───────────────────────────────────

def test_a_backend_failure_is_written_to_the_log_dir(tmp_home, no_self_heal):
    from tts.verified_synth import _surface_backend_exception
    try:
        raise RuntimeError('fail')
    except RuntimeError as e:
        _surface_backend_exception('kokoro', e)

    written = os.path.join(_log_dir(), 'tts_kokoro.err')
    assert os.path.isfile(written)
    with open(written, encoding='utf-8') as fp:
        assert 'RuntimeError: fail' in fp.read()
    assert not os.path.exists(
        os.path.join(_old_logs(tmp_home), 'tts_kokoro.err'))
    no_self_heal.assert_called_once()


# ── R5: a folder that cannot be made never stops the self-heal goal ──

def test_an_unwritable_log_folder_still_files_the_self_heal_goal(
        tmp_home, monkeypatch, tmp_path, no_self_heal):
    """The writer makes the folder inside its own try; the getter only
    joins a path.  Before #384 the getter fell back to the temp dir, which
    is what kept the second call (building handle_exception's context)
    from raising.  Both folders are made impossible here: the operator's
    log dir sits under a file, and so does the old home folder."""
    import tempfile
    # Today's fallback writes to the temp dir: keep that in tmp too.
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    blocker = tmp_path / 'a_file'
    blocker.write_text('not a folder')
    monkeypatch.setenv('NUNBA_LOG_DIR', str(blocker / 'logs'))
    (tmp_home / 'Documents').write_text('not a folder either')

    from tts.verified_synth import _surface_backend_exception
    try:
        raise RuntimeError('kokoro worker startup failed')
    except RuntimeError as e:
        _surface_backend_exception('kokoro', e)     # must not raise

    no_self_heal.assert_called_once()


# ── R6: the probe stays best-effort when HARTOS cannot be imported ──

def test_the_probe_error_write_never_aborts_the_probe(tmp_home):
    from tts import _torch_probe
    with patch.dict(sys.modules, {'core.platform_paths': None}):
        _torch_probe._write_probe_err('kokoro', 'probe output')   # no raise
