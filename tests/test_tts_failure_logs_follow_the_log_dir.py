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


from core.platform_paths import is_within as _is_under  # noqa: E402

from tests.test_package_installer import _FakePopen  # noqa: E402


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
        lambda *a, **k: _FakePopen(
            ['Collecting somepkg384\n',
             'ERROR: No matching distribution found for somepkg384\n'],
            returncode=1))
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


# ── R7-R9: review rv_4a72_62bc (M3, m1, m2) ──────────────────────────

def test_the_venv_log_path_makes_no_folder(tmp_home, monkeypatch, tmp_path):
    """A getter only joins a path; the writer (install_into_venv) makes
    the folder, as the other three writers do (M3)."""
    chosen = tmp_path / 'not_made_yet'
    monkeypatch.setenv('NUNBA_LOG_DIR', str(chosen))
    from tts.backend_venv import _venv_log_path
    assert _is_under(_venv_log_path('kokoro'), chosen)
    assert not chosen.exists()


def test_a_log_dir_that_cannot_be_imported_still_files_the_self_heal_goal(
        tmp_home, no_self_heal):
    """The getter now imports HARTOS core.platform_paths.  When that import
    fails, the error file is skipped and the goal is still filed (m1)."""
    from tts.verified_synth import _surface_backend_exception
    with patch.dict(sys.modules, {'core.platform_paths': None}):
        try:
            raise RuntimeError('kokoro worker startup failed')
        except RuntimeError as e:
            _surface_backend_exception('kokoro', e)     # must not raise
    no_self_heal.assert_called_once()


def test_the_self_heal_warning_names_the_pip_log_that_was_written(
        tmp_home, monkeypatch, tmp_path, caplog):
    """A missing 'yaml' is installed as 'pyyaml', and _run_pip logs it to
    pip_pyyaml.log.  The warning named pip_yaml.log, a file that is never
    written (m2)."""
    import logging
    import types

    from tts import _torch_probe, package_installer
    err = tmp_path / 'probe_kokoro.err'
    err.write_text("ModuleNotFoundError: No module named 'yaml'\n")
    monkeypatch.setattr(package_installer, '_hartos_engine_registry',
                        lambda: {'kokoro': types.SimpleNamespace(
                            required_package='kokoro', install_target='main')})
    monkeypatch.setattr(package_installer, 'registry_engine_id', lambda b: b)
    monkeypatch.setattr(package_installer, 'probe_err_path', lambda b: str(err))
    monkeypatch.setattr(package_installer, '_invalidate_import_cache',
                        lambda: None)
    monkeypatch.setattr(package_installer, '_run_pip',
                        lambda args, cb=None: (False, 'ERROR: no pyyaml'))
    monkeypatch.setattr(_torch_probe, '_resolve_paths', lambda: True)
    monkeypatch.setattr(_torch_probe, 'answer_when_known', lambda b, p: False)

    with caplog.at_level(logging.WARNING, logger='NunbaTTSInstaller'):
        ok, _healed = package_installer._self_heal_missing_transitives(
            'kokoro', max_iter=1)

    assert ok is False
    named = [r.getMessage() for r in caplog.records
             if 'Self-heal pip install' in r.getMessage()]
    assert len(named) == 1, named
    assert 'pip_pyyaml.log' in named[0], named[0]
    assert named[0].count(
        package_installer._pip_log_path(['install', '-U', 'pyyaml'])) == 1
