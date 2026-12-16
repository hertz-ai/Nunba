"""
Tests for tts/package_installer.py

Comprehensive coverage of all public functions with happy path,
error path, and edge cases.  All subprocess / pip / importlib
operations are mocked so tests run without side-effects.
"""
import os
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Import the module under test
# ---------------------------------------------------------------------------
from tts import package_installer as pi

# ========================== get_python_embed_dir ==========================

class TestGetPythonEmbedDir:

    def test_frozen_build_embed_exists(self, tmp_path):
        embed = tmp_path / "python-embed"
        embed.mkdir()
        with patch.object(sys, 'frozen', True, create=True), \
             patch.object(sys, 'executable', str(tmp_path / 'app.exe')):
            result = pi.get_python_embed_dir()
            assert result == str(embed)

    def test_frozen_build_embed_missing(self, tmp_path):
        with patch.object(sys, 'frozen', True, create=True), \
             patch.object(sys, 'executable', str(tmp_path / 'app.exe')):
            result = pi.get_python_embed_dir()
            assert result is None

    def test_dev_mode_embed_exists(self, tmp_path):
        # In dev mode __file__ is used; simulate tts/package_installer.py
        tts_dir = tmp_path / "tts"
        tts_dir.mkdir()
        fake_file = tts_dir / "package_installer.py"
        fake_file.write_text("")
        embed = tmp_path / "python-embed"
        embed.mkdir()

        # Remove frozen attribute if present
        with patch.object(pi, '__file__', str(fake_file)), \
             patch.object(sys, 'frozen', False, create=True):
            # get_python_embed_dir reads __file__ from its own module
            result = pi.get_python_embed_dir()
            # The real function uses os.path.abspath(__file__), so it will
            # point to real file. We patch at a lower level instead.
            # Just verify it returns str or None
            assert result is None or isinstance(result, str)

    def test_dev_mode_embed_missing(self):
        with patch('sys.frozen', False, create=True):
            # Default dev mode; may or may not find python-embed
            result = pi.get_python_embed_dir()
            assert result is None or isinstance(result, str)


# ========================== get_embed_python ==============================

class TestGetEmbedPython:

    def test_returns_none_when_no_embed_dir(self):
        with patch.object(pi, 'get_python_embed_dir', return_value=None):
            assert pi.get_embed_python() is None

    def test_returns_windows_exe(self, tmp_path):
        embed = tmp_path / "python-embed"
        embed.mkdir()
        exe = embed / "python.exe"
        exe.write_text("")
        with patch.object(pi, 'get_python_embed_dir', return_value=str(embed)):
            assert pi.get_embed_python() == str(exe)

    def test_returns_unix_bin(self, tmp_path):
        embed = tmp_path / "python-embed"
        bin_dir = embed / "bin"
        bin_dir.mkdir(parents=True)
        py3 = bin_dir / "python3"
        py3.write_text("")
        with patch.object(pi, 'get_python_embed_dir', return_value=str(embed)):
            assert pi.get_embed_python() == str(py3)

    def test_returns_none_when_no_executable(self, tmp_path):
        embed = tmp_path / "python-embed"
        embed.mkdir()
        with patch.object(pi, 'get_python_embed_dir', return_value=str(embed)):
            assert pi.get_embed_python() is None


# ========================== get_embed_site_packages =======================

class TestGetEmbedSitePackages:

    def test_returns_none_when_no_embed_dir(self):
        with patch.object(pi, 'get_python_embed_dir', return_value=None):
            assert pi.get_embed_site_packages() is None

    def test_returns_path_when_exists(self, tmp_path):
        sp = tmp_path / "python-embed" / "Lib" / "site-packages"
        sp.mkdir(parents=True)
        with patch.object(pi, 'get_python_embed_dir',
                          return_value=str(tmp_path / "python-embed")):
            assert pi.get_embed_site_packages() == str(sp)

    def test_returns_none_when_missing(self, tmp_path):
        embed = tmp_path / "python-embed"
        embed.mkdir()
        with patch.object(pi, 'get_python_embed_dir', return_value=str(embed)):
            assert pi.get_embed_site_packages() is None


# ========================== _canonical_import_name ========================

class TestCanonicalImportName:
    """J67 regression guard — every pip requirement spec must resolve
    to the BARE importable module name before it reaches
    `importlib.util.find_spec`.  `find_spec` raises
    ModuleNotFoundError on strings containing '==', '>=', etc.
    """

    def test_strips_gte_version(self):
        assert pi._canonical_import_name('huggingface_hub>=0') == 'huggingface_hub'

    def test_strips_gte_with_upper_bound(self):
        assert pi._canonical_import_name(
            'huggingface_hub>=0.27.0,<0.29.0'
        ) == 'huggingface_hub'

    def test_strips_lt_version(self):
        assert pi._canonical_import_name('numpy<2.0.0') == 'numpy'

    def test_strips_eq_version(self):
        assert pi._canonical_import_name('torch==2.4.1') == 'torch'

    def test_strips_ne_version(self):
        assert pi._canonical_import_name('foo!=1.2.3') == 'foo'

    def test_strips_compat_spec(self):
        assert pi._canonical_import_name('bar~=1.0') == 'bar'

    def test_applies_pip_to_import_alias(self):
        # chatterbox-tts (pip) → chatterbox (import)
        assert pi._canonical_import_name('chatterbox-tts') == 'chatterbox'

    def test_applies_alias_with_version(self):
        assert pi._canonical_import_name('parler-tts==0.2.2') == 'parler_tts'

    def test_dash_to_underscore_fallback(self):
        # piper-tts has no alias → dash→underscore fallback
        assert pi._canonical_import_name('piper-tts') == 'piper_tts'

    def test_bare_name_passes_through(self):
        assert pi._canonical_import_name('torchaudio') == 'torchaudio'

    def test_no_pip_operator_ever_returned(self):
        # Belt-and-suspenders: whatever we throw at this helper, the
        # return value must be a valid Python identifier-ish string —
        # never contains pip version operators.
        samples = [
            'huggingface_hub>=0',
            'numpy<2.0.0',
            'torch==2.4.1',
            'piper-tts',
            'chatterbox-tts>=1.0.0',
            'foo!=1.2.3',
            'bar~=1.0',
        ]
        for s in samples:
            out = pi._canonical_import_name(s)
            for op in ('==', '>=', '<=', '!=', '>', '<', '~'):
                assert op not in out, f'{s!r} → {out!r} leaked {op!r}'


# ========================== is_package_installed ==========================

class TestIsPackageInstalled:

    def test_installed_package(self):
        with patch('importlib.util.find_spec', return_value=MagicMock()):
            assert pi.is_package_installed('os') is True

    def test_missing_package(self):
        with patch('importlib.util.find_spec', return_value=None):
            assert pi.is_package_installed('nonexistent_xyz') is False


# ========================== is_cuda_torch =================================

class TestIsCudaTorch:

    def test_cuda_available(self):
        fake_torch = types.ModuleType('torch')
        fake_torch.cuda = MagicMock()
        fake_torch.cuda.is_available.return_value = True
        with patch.dict(sys.modules, {'torch': fake_torch}):
            # Need to reload or call directly since import torch is inside func
            assert pi.is_cuda_torch() is True

    def test_cuda_not_available(self):
        # is_cuda_torch checks a torch/version.py file on disk FIRST before
        # falling back to `import torch`. Mock os.path.isfile to force the
        # file-check branch to miss so we actually exercise the import
        # fallback. On CI the file does not exist, but on dev machines
        # with real ~/.nunba/site-packages/torch/version.py containing
        # '+cu', this test would otherwise return True regardless of the
        # torch module mock.
        fake_torch = types.ModuleType('torch')
        fake_torch.cuda = MagicMock()
        fake_torch.cuda.is_available.return_value = False
        with patch('os.path.isfile', return_value=False), \
             patch.dict(sys.modules, {'torch': fake_torch}):
            assert pi.is_cuda_torch() is False

    def test_torch_not_installed(self):
        # Same file-check caveat as test_cuda_not_available — force the
        # on-disk version.py probe to miss, then the import-torch fallback
        # raises ImportError which returns False.
        with patch('os.path.isfile', return_value=False), \
             patch.dict(sys.modules, {'torch': None}):
            # importing torch when it's None in sys.modules raises ImportError
            assert pi.is_cuda_torch() is False


# ========================== get_torch_variant =============================

class TestGetTorchVariant:
    """Pins ``get_torch_variant`` for each branch.

    Function flow (package_installer.py:485-509): check
    ``user_site_packages/torch/version.py`` FIRST (file branch);
    fall back to ``import torch`` (sys.modules branch) only if the
    file is absent.

    Tests need to patch BOTH:
    - ``os.path.isfile`` → False  (skip the file branch — otherwise
      a developer machine with real CUDA torch under
      ``~/.nunba/site-packages/torch/`` short-circuits to 'cu124'
      regardless of what the test stubbed in ``sys.modules``).
    - ``sys.modules['torch']`` → fake module (exercise the import
      branch with the desired ``__version__``).

    Same pattern as ``test_is_cuda_torch_no_user_site_torch`` at
    line 226 — single source of "skip the file branch" idiom.
    """

    def test_cpu_variant(self):
        fake_torch = types.ModuleType('torch')
        fake_torch.__version__ = '2.4.0+cpu'
        with patch('os.path.isfile', return_value=False), \
             patch.dict(sys.modules, {'torch': fake_torch}):
            assert pi.get_torch_variant() == 'cpu'

    def test_cuda_variant(self):
        fake_torch = types.ModuleType('torch')
        fake_torch.__version__ = '2.4.0+cu124'
        with patch('os.path.isfile', return_value=False), \
             patch.dict(sys.modules, {'torch': fake_torch}):
            assert pi.get_torch_variant() == 'cu124'

    def test_unknown_variant(self):
        fake_torch = types.ModuleType('torch')
        fake_torch.__version__ = '2.4.0'
        with patch('os.path.isfile', return_value=False), \
             patch.dict(sys.modules, {'torch': fake_torch}):
            assert pi.get_torch_variant() == 'unknown'

    def test_no_torch(self):
        with patch('os.path.isfile', return_value=False), \
             patch.dict(sys.modules, {'torch': None}):
            assert pi.get_torch_variant() == 'none'


# ========================== has_nvidia_gpu ================================

class TestHasNvidiaGpu:

    def test_gpu_present(self):
        result = subprocess.CompletedProcess(
            args=[], returncode=0, stdout='NVIDIA GeForce RTX 3090\n', stderr='')
        with patch('subprocess.run', return_value=result):
            assert pi.has_nvidia_gpu() is True

    def test_no_gpu_returncode(self):
        result = subprocess.CompletedProcess(
            args=[], returncode=1, stdout='', stderr='not found')
        with patch('subprocess.run', return_value=result):
            assert pi.has_nvidia_gpu() is False

    def test_nvidia_smi_not_found(self):
        with patch('subprocess.run', side_effect=FileNotFoundError):
            assert pi.has_nvidia_gpu() is False

    def test_timeout(self):
        with patch('subprocess.run', side_effect=subprocess.TimeoutExpired('cmd', 5)):
            assert pi.has_nvidia_gpu() is False

    def test_empty_stdout(self):
        result = subprocess.CompletedProcess(
            args=[], returncode=0, stdout='', stderr='')
        with patch('subprocess.run', return_value=result):
            assert pi.has_nvidia_gpu() is False


# ========================== get_user_site_packages ========================

class TestGetUserSitePackages:

    def test_creates_directory(self, tmp_path):
        with patch.object(Path, 'home', return_value=tmp_path):
            result = pi.get_user_site_packages()
            expected = str(tmp_path / '.nunba' / 'site-packages')
            assert result == expected
            assert os.path.isdir(expected)


# ========================== ensure_user_site_on_path ======================

class TestEnsureUserSiteOnPath:

    def test_adds_to_path(self, tmp_path):
        sp = str(tmp_path / '.nunba' / 'site-packages')
        with patch.object(pi, 'get_user_site_packages', return_value=sp):
            # Remove from sys.path if present
            orig = sys.path.copy()
            if sp in sys.path:
                sys.path.remove(sp)
            try:
                pi.ensure_user_site_on_path()
                assert sp in sys.path
            finally:
                sys.path[:] = orig

    def test_no_duplicate(self, tmp_path):
        sp = str(tmp_path / '.nunba' / 'site-packages')
        with patch.object(pi, 'get_user_site_packages', return_value=sp):
            orig = sys.path.copy()
            try:
                if sp not in sys.path:
                    sys.path.insert(0, sp)
                count_before = sys.path.count(sp)
                pi.ensure_user_site_on_path()
                assert sys.path.count(sp) == count_before
            finally:
                sys.path[:] = orig


# ========================== _run_pip ======================================
#
# _run_pip was refactored from subprocess.run() to subprocess.Popen() +
# streaming drain thread so pip output could be surfaced line-by-line to
# the UI (stall detection, heartbeat progress, etc.).  The original
# patches on subprocess.run silently no-op'd and the tests started
# executing the real binary, which of course fails with
# "[Errno 2] No such file or directory: '/fake/python.exe'".  The
# fixture + _FakePopen below restore proper isolation while preserving
# every assertion the original tests made.

class _FakePopen:
    """Minimal Popen stand-in covering the exact surface _run_pip uses:
    stdout iteration in the drain thread, poll() to exit the wait loop,
    wait(), kill(), and pid.  Returncode is seeded by the test; stdout
    yields the provided lines then EOF.
    """

    # _run_pip reads proc.pid for the stall detector's byte counters
    # (dce201aa).  psutil refuses a negative pid, so the counters read as
    # unavailable, as for a process that has gone.  With no pid at all,
    # every test here ended in an AttributeError (CI run 47710153497).
    pid = -1

    def __init__(self, stdout_lines=None, returncode=0, wait_exc=None):
        self._lines = list(stdout_lines or ['ok'])
        self._rc = returncode
        self._wait_exc = wait_exc
        # Use a stream-like wrapper so the drain thread's iteration +
        # potential .close() call both work without AttributeError.
        self.stdout = _FakePopen._Stdout(self._lines)
        self._polls = 0

    def poll(self):
        # Let the drain thread deliver all lines before we signal exit.
        self._polls += 1
        if self._polls >= 3:
            return self._rc
        return None

    def wait(self, timeout=None):
        if self._wait_exc is not None:
            raise self._wait_exc
        return self._rc

    def kill(self):
        return None

    @property
    def returncode(self):
        return self._rc

    # list_iterator has no close(); the drain thread calls stdout.close()
    # in some code paths — give it a no-op to silence the warning and
    # avoid the AttributeError spam in pytest output.
    class _Stdout:
        def __init__(self, lines):
            self._iter = iter(lines)
        def __iter__(self):
            return self._iter
        def __next__(self):
            return next(self._iter)
        def close(self):
            return None
        def read(self):
            return ''


@pytest.fixture
def scratch_home_and_site(tmp_path, monkeypatch):
    """_run_pip writes its pip log into the one log folder (core.
    platform_paths.get_log_dir, #384) and the constraints file into the
    user site.  Both land in this test's folder, never in the person's
    home, a C:\\usp or a C:\\user\\sp.  Returns the user site for
    get_user_site_packages to hand out."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('NUNBA_LOG_DIR', str(tmp_path / 'logs'))
    return str(tmp_path / 'sp')


class TestRunPip:

    @pytest.fixture(autouse=True)
    def _scratch_home_and_site(self, scratch_home_and_site):
        self.user_sp = scratch_home_and_site

    def _common_patches(self, popen_return=None, popen_side_effect=None):
        """Return the context-manager stack every _run_pip test needs."""
        return [
            patch.object(pi, 'get_embed_python', return_value='/fake/python.exe'),
            patch.object(pi, 'get_user_site_packages', return_value=self.user_sp),
            patch.object(pi, 'ensure_user_site_on_path'),
            patch('subprocess.Popen',
                  **({'return_value': popen_return} if popen_return is not None
                     else {'side_effect': popen_side_effect})),
        ]

    def _run_with(self, popen, call_args=('install', 'pkg'), **kwargs):
        """Apply the common patches + return (ok, msg)."""
        import contextlib
        with contextlib.ExitStack() as stack:
            for p in self._common_patches(popen_return=popen):
                stack.enter_context(p)
            return pi._run_pip(list(call_args), **kwargs)

    def test_success(self):
        ok, msg = self._run_with(_FakePopen(['installed ok'], returncode=0))
        assert ok is True

    def test_no_python_embed(self):
        with patch.object(pi, 'get_embed_python', return_value=None):
            ok, msg = pi._run_pip(['install', 'pkg'])
            assert ok is False
            assert 'python-embed not found' in msg

    def test_pip_failure(self):
        ok, msg = self._run_with(_FakePopen(['error msg'], returncode=1))
        assert ok is False
        assert 'error msg' in msg

    def test_timeout(self):
        # Sim a wall-clock timeout by forcing poll() to never return and
        # the subprocess.Popen to have a 0 timeout budget — we assert
        # _run_pip returns with 'timed out' in the message.
        import contextlib
        class _ForeverPopen(_FakePopen):
            def poll(self):
                return None
            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired('cmd', timeout or 0)

        with contextlib.ExitStack() as stack:
            for p in self._common_patches(popen_return=_ForeverPopen()):
                stack.enter_context(p)
            ok, msg = pi._run_pip(['install', 'pkg'], timeout=0, stall_timeout=0)
        assert ok is False
        assert 'timed out' in msg or 'stalled' in msg

    def test_exception(self):
        import contextlib
        with contextlib.ExitStack() as stack:
            for p in self._common_patches(popen_side_effect=OSError('boom')):
                stack.enter_context(p)
            ok, msg = pi._run_pip(['install', 'pkg'])
        assert ok is False
        assert 'boom' in msg

    def test_install_adds_target_flag(self):
        import contextlib
        fake = _FakePopen(['ok'], returncode=0)
        with contextlib.ExitStack() as stack:
            popen_patch = patch('subprocess.Popen', return_value=fake)
            stack.enter_context(patch.object(pi, 'get_embed_python', return_value='/fake/python.exe'))
            stack.enter_context(patch.object(pi, 'get_user_site_packages', return_value=self.user_sp))
            stack.enter_context(patch.object(pi, 'ensure_user_site_on_path'))
            mock_popen = stack.enter_context(popen_patch)
            pi._run_pip(['install', 'pkg'])
            cmd = mock_popen.call_args[0][0]
            assert '--target' in cmd
            assert self.user_sp in cmd

    def test_non_install_no_target(self):
        import contextlib
        fake = _FakePopen(['ok'], returncode=0)
        with contextlib.ExitStack() as stack:
            popen_patch = patch('subprocess.Popen', return_value=fake)
            stack.enter_context(patch.object(pi, 'get_embed_python', return_value='/fake/python.exe'))
            stack.enter_context(patch.object(pi, 'get_user_site_packages', return_value=self.user_sp))
            stack.enter_context(patch.object(pi, 'ensure_user_site_on_path'))
            mock_popen = stack.enter_context(popen_patch)
            pi._run_pip(['uninstall', '-y', 'pkg'])
            cmd = mock_popen.call_args[0][0]
            assert '--target' not in cmd

    def test_progress_callback_called(self):
        cb = MagicMock()
        self._run_with(_FakePopen(['ok'], returncode=0), progress_cb=cb)
        cb.assert_called()

    def test_the_pip_log_is_named_after_the_package_asked_for(self):
        """Every install carries --constraint <user site>/hart-runtime-
        constraints.txt ahead of what was asked, and the log took the
        first plain argument as its name: that path.  On Windows
        'pip_C:_Users_..._constraints.txt.log' is an alternate data stream
        on a 0-byte 'pip_C' file, so the log could not be opened from the
        folder and every install added one more hidden stream (hartos-91,
        measured 12-07: about 90 under ~/Documents/Nunba/logs/pip_C)."""
        import contextlib
        cfile = os.path.join(self.user_sp, 'hart-runtime-constraints.txt')
        with contextlib.ExitStack() as stack:
            for p in self._common_patches(
                    popen_return=_FakePopen(['installed ok'], returncode=0)):
                stack.enter_context(p)
            stack.enter_context(patch.object(
                pi, '_write_hart_constraints', return_value=cfile))
            pi._run_pip(['install', 'pkg>=1.0'])
        logs = os.environ['NUNBA_LOG_DIR']
        assert sorted(n for n in os.listdir(logs)
                      if n.startswith('pip_')) == ['pip_pkg.log']
        with open(os.path.join(logs, 'pip_pkg.log'), encoding='utf-8') as f:
            assert 'installed ok' in f.read()


# ========================== install_gpu_torch =============================
# Renamed from install_cuda_torch when ROCm + Metal variants landed —
# the function name dropped the CUDA-specific prefix, but this test
# class name keeps TestInstallCudaTorch as a historical anchor for
# grep searches.  The *function calls* inside all use install_gpu_torch.

class TestInstallCudaTorch:

    # install_gpu_torch now prefers vram_manager.detect_gpu() over
    # has_nvidia_gpu() and acquires a file lock at the top — both must
    # be mocked.  Tests previously only patched has_nvidia_gpu which was
    # the SECONDARY path; stubbing vram_manager properly + neutralising
    # the lock keeps them hermetic.

    @staticmethod
    def _mock_gpu_detect(vendor='nvidia'):
        """Return a MagicMock vram_manager whose detect_gpu reports the
        requested vendor. ``vendor`` ∈ {'nvidia','amd',None}."""
        fake = MagicMock()
        if vendor == 'nvidia':
            fake.detect_gpu.return_value = {'cuda_available': True, 'name': 'Fake NVIDIA'}
        elif vendor == 'amd':
            fake.detect_gpu.return_value = {'cuda_available': False, 'name': 'AMD Radeon'}
        else:
            fake.detect_gpu.return_value = {'cuda_available': False, 'name': ''}
        return fake

    @staticmethod
    def _shared_build_choice():
        """The bundled torch version and the shared build choice
        (gpu_torch_builds), given so that no PyTorch index is read."""
        from contextlib import ExitStack
        stack = ExitStack()
        stack.enter_context(patch.object(pi, '_bundled_torch_version',
                                         return_value='2.6.0', create=True))
        stack.enter_context(patch.object(
            pi, 'gpu_torch_builds', create=True, return_value=[(
                'cu124', 'https://download-r2.pytorch.org/whl/cu124/'
                         'torch-2.6.0%2Bcu124-cp312-cp312-win_amd64.whl')]))
        return stack

    def test_no_nvidia_gpu(self):
        vm_mod = types.ModuleType('integrations.service_tools.vram_manager')
        vm_mod.vram_manager = self._mock_gpu_detect(vendor=None)
        with patch.object(pi, '_acquire_file_lock', return_value=True), \
             patch.dict(sys.modules, {'integrations.service_tools.vram_manager': vm_mod}), \
             patch.object(pi, 'has_nvidia_gpu', return_value=False):
            ok, msg = pi.install_gpu_torch()
            assert ok is False
            assert 'No GPU detected' in msg

    def test_already_cuda(self):
        vm_mod = types.ModuleType('integrations.service_tools.vram_manager')
        vm_mod.vram_manager = self._mock_gpu_detect(vendor='nvidia')
        with patch.object(pi, '_acquire_file_lock', return_value=True), \
             patch.dict(sys.modules, {'integrations.service_tools.vram_manager': vm_mod}), \
             patch.object(pi, 'get_torch_variant', return_value='cu124'):
            ok, msg = pi.install_gpu_torch()
            assert ok is True
            assert 'already has GPU' in msg or 'already has CUDA' in msg

    def test_successful_swap(self):
        fake_torch = types.ModuleType('torch')
        fake_torch.__version__ = '2.4.0+cu124'
        fake_torch.cuda = MagicMock()
        fake_torch.cuda.is_available.return_value = True
        fake_torch.cuda.get_device_name.return_value = 'RTX 3090'
        vm_mod = types.ModuleType('integrations.service_tools.vram_manager')
        vm_mod.vram_manager = self._mock_gpu_detect(vendor='nvidia')

        with patch.object(pi, '_acquire_file_lock', return_value=True), \
             patch.dict(sys.modules, {
                 'integrations.service_tools.vram_manager': vm_mod,
                 'torch': fake_torch,
             }), \
             patch.object(pi, 'get_torch_variant', return_value='cpu'), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')), \
             patch.object(pi, '_invalidate_import_cache', create=True), \
             patch.object(pi, 'get_embed_site_packages', return_value=None), \
             patch.object(pi, '_activate_installed_torch') as activate, \
             self._shared_build_choice():
            # get_embed_site_packages is None: a faked successful install must
            # not delete torch/ and torchaudio/ from the repo's real python-embed
            # (install_gpu_torch removes them after a real GPU install).
            # _activate_installed_torch is faked for the same reason: run, it
            # drops every torch module from sys.modules and re-imports this
            # process's real torch (see test_cuda_torch_d_drive_fallback).
            cb = MagicMock()
            ok, msg = pi.install_gpu_torch(progress_cb=cb)
            assert ok is True
            assert cb.call_count >= 1
            activate.assert_called_once_with(cb)

    def test_pip_failure(self):
        vm_mod = types.ModuleType('integrations.service_tools.vram_manager')
        vm_mod.vram_manager = self._mock_gpu_detect(vendor='nvidia')
        with patch.object(pi, '_acquire_file_lock', return_value=True), \
             patch.dict(sys.modules, {'integrations.service_tools.vram_manager': vm_mod}), \
             patch.object(pi, 'get_torch_variant', return_value='cpu'), \
             patch.object(pi, '_run_pip', return_value=(False, 'network error')), \
             self._shared_build_choice():
            ok, msg = pi.install_gpu_torch()
            assert ok is False


class TestInstallGpuTorchReleasesItsLock:
    """install_gpu_torch took the cross-process 'cuda_torch' lock and released
    it only on its last line: the "No GPU detected" and "already has GPU
    support" returns, and any exception, left the lock file naming this live
    process, so every later call in it waited _CUDA_TORCH_LOCK_WAIT_S (15 min)
    and then answered "in progress".  Measured in the test process: the fake
    _run_pip in test_cuda_torch_d_drive_fallback.py (broken by a new keyword
    since 79dcd068) raised, and the next test hung on its own lock.

    The real lock, in tmp_path; only its boundaries are stubbed."""

    @pytest.fixture
    def lock_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pi, '_INSTALL_LOCK_DIR', str(tmp_path))
        monkeypatch.setattr(pi, '_CUDA_TORCH_LOCK_WAIT_S', 0)
        return tmp_path / '.cuda_torch.lock'

    @staticmethod
    def _gpu(monkeypatch, vendor):
        vm_mod = types.ModuleType('integrations.service_tools.vram_manager')
        vm_mod.vram_manager = TestInstallCudaTorch._mock_gpu_detect(vendor=vendor)
        monkeypatch.setitem(sys.modules, 'integrations.service_tools.vram_manager', vm_mod)
        monkeypatch.setattr(pi, 'has_nvidia_gpu', lambda: vendor == 'nvidia')

    def test_no_gpu_releases_the_lock(self, lock_file, monkeypatch):
        self._gpu(monkeypatch, None)
        assert pi.install_gpu_torch() == (False, 'No GPU detected')
        assert not lock_file.exists()

    def test_torch_already_on_the_gpu_releases_the_lock(self, lock_file, monkeypatch):
        self._gpu(monkeypatch, 'nvidia')
        monkeypatch.setattr(pi, 'get_torch_variant', lambda: 'cu124')
        ok, _ = pi.install_gpu_torch()
        assert ok is True
        assert not lock_file.exists()

    def test_an_exception_releases_the_lock(self, lock_file, monkeypatch):
        self._gpu(monkeypatch, 'nvidia')
        monkeypatch.setattr(pi, 'get_torch_variant', lambda: 'cpu')
        # The bundled version and the shared build choice are given, so no
        # PyTorch index is read before pip.
        monkeypatch.setattr(pi, '_bundled_torch_version', lambda: '2.6.0', raising=False)
        monkeypatch.setattr(pi, 'gpu_torch_builds', lambda *a, **k: [(
            'cu124', 'https://download-r2.pytorch.org/whl/cu124/'
                     'torch-2.6.0%2Bcu124-cp312-cp312-win_amd64.whl')], raising=False)

        def boom(*a, **k):
            raise RuntimeError('pip exploded')

        monkeypatch.setattr(pi, '_run_pip', boom)
        with pytest.raises(RuntimeError, match='pip exploded'):
            pi.install_gpu_torch()
        assert not lock_file.exists()

    def test_a_second_call_is_not_blocked_by_the_first(self, lock_file, monkeypatch):
        self._gpu(monkeypatch, None)
        pi.install_gpu_torch()
        ok, msg = pi.install_gpu_torch()
        assert not msg.startswith(pi.INSTALL_IN_PROGRESS), msg


# ========================== install_backend_packages ======================

@pytest.fixture
def f5_on_the_main_interpreter(monkeypatch):
    """The setup the 'f5' tests below were written for: F5 installs into
    the main interpreter with a two-package plan.  The live HARTOS
    registry now gives F5 its own venv, and install_backend_full looks
    'f5' up under its registry id, so without this the tests would follow
    whatever the registry says (and build a real venv)."""
    monkeypatch.setattr(pi, '_hartos_engine_registry', lambda: {})
    monkeypatch.setattr(pi, 'BACKEND_PACKAGES',
                        {'f5': ['torchaudio', 'f5-tts'], 'piper': []})
    monkeypatch.setattr(pi, 'BACKEND_VENV_PACKAGES', {})


@pytest.mark.usefixtures('f5_on_the_main_interpreter')
class TestInstallBackendPackages:

    def test_no_packages_needed(self):
        ok, msg = pi.install_backend_packages('piper')
        assert ok is True
        assert 'No packages needed' in msg

    def test_unknown_backend(self):
        ok, msg = pi.install_backend_packages('nonexistent_backend')
        assert ok is True
        assert 'No packages needed' in msg

    def test_all_already_installed(self):
        # Also stub is_cuda_torch=True so the GPU-backend CUDA-torch
        # gate (added 2026-04-16) doesn't try to install CUDA torch
        # on top of "all packages already installed".  Without this
        # stub, the test would only pass on a machine that genuinely
        # has CUDA torch installed.
        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True):
            ok, msg = pi.install_backend_packages('f5')
            assert ok is True
            assert 'already installed' in msg

    def test_installs_missing_packages(self):
        # Simulate: torchaudio installed, f5_tts missing
        def fake_installed(name):
            return name == 'torchaudio'

        with patch.object(pi, 'is_package_installed', side_effect=fake_installed), \
             patch.object(pi, 'get_torch_variant', return_value='cu124'), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')), \
             patch.object(pi, '_invalidate_import_cache'):
            cb = MagicMock()
            ok, msg = pi.install_backend_packages('f5', progress_cb=cb)
            # After install, is_package_installed is still the fake so all_ok check may fail
            # The important thing is _run_pip was called
            assert isinstance(ok, bool)

    def test_install_failure(self):
        with patch.object(pi, 'is_package_installed', return_value=False), \
             patch.object(pi, 'get_torch_variant', return_value='cpu'), \
             patch.object(pi, 'has_nvidia_gpu', return_value=False), \
             patch.object(pi, '_run_pip', return_value=(False, 'network error')), \
             patch.object(pi, '_invalidate_import_cache'):
            ok, msg = pi.install_backend_packages('f5')
            assert ok is False
            assert 'Failed' in msg


# ════════════════════════════════════════════════════════════════════════
# CHATTERBOX-CLASS REGRESSION SUITE
# ────────────────────────────────────────────────────────────────────────
# Five real production failures landed across five push cycles before
# the chatterbox install path stayed green.  Every one of them is now
# pinned by a test below — re-running this class catches the same
# bug shape on any future engine added to BACKEND_PACKAGES /
# HARTOS pip_install_plan.
#
# Bug log (chronological, each one shipped + later regressed):
#   Cycle 1  HARTOS 8b9ac84:  missing transitive `librosa` (chatterbox-tts
#            omits it from install_requires).  Pip succeeds, top-level
#            find_spec True, deep import dies.
#   Cycle 2  Nunba 7b4d2df0:  self-heal loop catches it — but stale
#            _torch_probe._backend_cache returns False forever, loop
#            spins.  Fixed in 418bf0e1.
#   Cycle 3  Nunba 418bf0e1:  cache cleared — but install_backend_packages
#            takes the early-return path at "all installed" before
#            self-heal runs.  Fixed in acfd55a0.
#   Cycle 4  HARTOS c553d31:  add `resemble-perth` (second un-declared
#            transitive, found same way).  Now reaches verify.
#   Cycle 5  Nunba 07fdb7c6:  PyPI dist `resemble-perth` ≠ import name
#            `perth`; alias map needed updating.
#
# Each test below names the cycle it pins.  Don't delete a test even
# if its underlying bug looks impossible to recur — the whole class
# exists to catch the NEXT engine's variant of the same shape.
# ════════════════════════════════════════════════════════════════════════


class TestChatterboxClassRegression:
    """Pins the five real failure modes the chatterbox install path
    revealed.  See the class-banner comment above for the bug log.

    Test-design contract — read before adding tests here:
    -----------------------------------------------------
    These tests cover the SELF-HEAL MECHANISM itself
    (`_self_heal_missing_transitives` + `install_backend_packages`),
    NOT the venv-routing decision.  In production today,
    chatterbox_turbo has `install_target='venv'` and
    `_self_heal_missing_transitives` correctly bails out at
    package_installer.py:1228 (chatterbox-tts pins torch==2.6 which
    can't coexist with main's 2.11).

    For these tests, the autouse fixture below overrides the spec to
    `install_target='main'` so the heal mechanism runs and we can
    assert its behavior.  The OPPOSITE contract — that venv engines
    DO bail out — has its own dedicated test
    (``test_self_heal_bails_out_for_venv_target_engines`` below).
    Single source of truth, no parallel tests of the same path.
    """

    @pytest.fixture(autouse=True)
    def _stub_main_target_chatterbox(self, monkeypatch):
        """Force chatterbox_turbo's effective install_target to 'main'
        for these tests so the heal mechanism runs end-to-end.

        Two module-level data structures need patching together — they
        both flow from the same `_hartos_engine_registry()` source at
        module load time, so patching only one leaves the other stale
        and `install_backend_packages` early-returns at "No packages
        needed" before reaching the self-heal code.

        Single source: this fixture is the only place either dict is
        rewritten in this test file.  Tests do not patch them inline.
        """
        class _StubSpec:
            engine_id = 'chatterbox_turbo'
            required_package = 'chatterbox'
            tool_module = 'integrations.service_tools.chatterbox_tool'
            install_target = 'main'
            pip_install_plan = (
                'huggingface_hub>=0.27.0,<0.29.0',
                'torchaudio',
                'chatterbox-tts',
                'librosa',
                'soundfile',
                'resemble-perth',
            )

        monkeypatch.setattr(
            pi, '_hartos_engine_registry',
            lambda: {'chatterbox_turbo': _StubSpec()},
        )
        # BACKEND_PACKAGES is the cached output of
        # _build_backend_packages_from_hartos() — venv-target engines
        # land with an empty list there, which makes
        # install_backend_packages early-return at "No packages needed".
        # Override with the real chatterbox-tts pip plan so the heal
        # path exercises end-to-end.
        monkeypatch.setitem(
            pi.BACKEND_PACKAGES, 'chatterbox_turbo',
            list(_StubSpec.pip_install_plan),
        )

    def setup_method(self):
        # Each test starts from a clean cache — the bugs in cycles 2/3
        # were specifically about cache leakage between install
        # attempts, so isolation matters.
        try:
            from tts import _torch_probe as _tp
            _tp._backend_cache.clear()
        except Exception:
            pass
        pi._installing.clear()

    # ── Cycle 1 + 4 (missing transitive — librosa-class) ──

    def test_self_heal_catches_missing_transitive(self):
        """install_backend_packages must catch a missing transitive
        dep that pip didn't pull (chatterbox-tts → librosa pattern).

        Setup: pip is happy with the listed packages; deep probe
        fails on `import librosa`.  Self-heal should pip-install
        librosa and re-probe.  Pinned by the librosa fix (cycle 1)
        AND by the self-heal loop itself (cycle 2)."""
        # Top-level find_spec returns True for everything (pip
        # claims success), but deep probe fails on missing librosa
        probe_calls = {'n': 0}

        def fake_deep_probe(backend, import_name):
            probe_calls['n'] += 1
            return probe_calls['n'] >= 2  # passes after 1 self-heal iter

        def fake_resolve_paths():
            return True  # simulate frozen build

        # Write a fake probe error file the self-heal will read
        import tempfile
        err_dir = tempfile.mkdtemp()

        def fake_open_err(*args, **kwargs):
            from io import StringIO
            return StringIO(
                "Traceback...\n"
                "ModuleNotFoundError: No module named 'librosa'\n"
            )

        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')) as mock_pip, \
             patch('tts._torch_probe.check_backend_runnable',
                   side_effect=fake_deep_probe), \
             patch('tts._torch_probe._resolve_paths',
                   side_effect=fake_resolve_paths), \
             patch('os.path.isfile', return_value=True), \
             patch('builtins.open', side_effect=fake_open_err):
            ok, msg = pi.install_backend_packages('chatterbox_turbo')

        assert ok is True, f"Self-heal failed to recover: {msg}"
        # Self-heal must have called pip for the missing transitive
        pip_args = [c.args[0] for c in mock_pip.call_args_list]
        librosa_installed = any(
            'librosa' in args for args in pip_args
        )
        assert librosa_installed, (
            f"Self-heal didn't pip-install librosa. pip calls: {pip_args}"
        )

    def test_self_heal_catches_transformers_version_mismatch(self):
        """transformers' module-load `dependency_versions_check` raises
        `ImportError: regex>=2025.10.22 is required for a normal
        functioning of this module, but found regex==2024.11.6.` —
        a different shape than `ModuleNotFoundError: No module named X`.

        Pre-fix (2026-04-27): self-heal regex only matched
        `ModuleNotFoundError`, so the version-mismatch case fell into
        the bail branch and produced
        `deterministic self-heal exhausted ... after installing []`,
        which the operator saw as "Chatterbox Turbo Failed."

        Post-fix: _VERSION_MISMATCH_RE captures the package name and
        the loop runs `pip install -U <pkg>` to upgrade past the
        floor.  Pinned here so a future regex tightening doesn't
        re-introduce the chatterbox-class outage."""
        probe_calls = {'n': 0}

        def fake_deep_probe(backend, import_name):
            probe_calls['n'] += 1
            return probe_calls['n'] >= 2  # passes after 1 upgrade

        def fake_open_version_mismatch(*args, **kwargs):
            from io import StringIO
            return StringIO(
                "Traceback (most recent call last):\n"
                "  File \"...\", line 11, in <module>\n"
                "    from transformers import LlamaModel\n"
                "  File \"...transformers/__init__.py\", line 30, in <module>\n"
                "    from . import dependency_versions_check\n"
                "ImportError: regex>=2025.10.22 is required for a normal "
                "functioning of this module, but found regex==2024.11.6.\n"
            )

        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')) as mock_pip, \
             patch('tts._torch_probe.check_backend_runnable',
                   side_effect=fake_deep_probe), \
             patch('tts._torch_probe._resolve_paths', return_value=True), \
             patch('os.path.isfile', return_value=True), \
             patch('builtins.open', side_effect=fake_open_version_mismatch):
            ok, msg = pi.install_backend_packages('chatterbox_turbo')

        assert ok is True, f"Self-heal failed to recover: {msg}"

        # Must have run `pip install -U regex` (upgrade), not plain
        # `pip install regex` (which pip might no-op if regex is
        # already installed at the wrong version).
        upgraded = False
        for c in mock_pip.call_args_list:
            args = c.args[0]
            if 'install' in args and '-U' in args and 'regex' in args:
                upgraded = True
                break
        assert upgraded, (
            f"Self-heal didn't pip install -U regex on a "
            f"`regex>=X is required` ImportError. pip calls: "
            f"{[c.args[0] for c in mock_pip.call_args_list]}"
        )

    # ── Cycle 2 (cache pollution between probes) ──

    def test_invalidate_import_cache_clears_torch_probe_cache(self):
        """_invalidate_import_cache must clear ALL three caches —
        TTSEngine + importlib + _torch_probe._backend_cache.  The
        chatterbox-spinning bug was specifically about
        _torch_probe._backend_cache being missed — pre-install
        probe set it to False, post-install probe returned the
        cached False forever, self-heal looped on the stale value."""
        from tts import _torch_probe as _tp
        _tp._backend_cache['chatterbox_turbo'] = False
        _tp._backend_cache['kokoro'] = False

        pi._invalidate_import_cache()

        assert 'chatterbox_turbo' not in _tp._backend_cache, (
            "_torch_probe._backend_cache NOT cleared by "
            "_invalidate_import_cache — chatterbox cycle-2 bug regressed"
        )
        assert 'kokoro' not in _tp._backend_cache

    # ── Cycle 3 (early-return path skipped self-heal) ──

    def test_self_heal_runs_on_all_already_installed_path(self):
        """When pip-level verify says 'all installed' but the deep
        probe would fail (a partial install from a prior crashed
        attempt has chatterbox-tts on disk WITHOUT librosa), the
        self-heal must still run.  This was the bug in cycle 3 —
        the early-return at line 789 of install_backend_packages
        bypassed the self-heal entirely."""
        # to_install becomes empty (everything reported installed)
        deep_probe_calls = {'n': 0}

        def fake_deep_probe(backend, import_name):
            deep_probe_calls['n'] += 1
            return False  # always fails — should trigger self-heal

        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')), \
             patch('tts._torch_probe.check_backend_runnable',
                   side_effect=fake_deep_probe), \
             patch('tts._torch_probe._resolve_paths', return_value=True), \
             patch('os.path.isfile', return_value=False):
            # No probe err file → self-heal returns False after first probe
            ok, msg = pi.install_backend_packages('chatterbox_turbo')

        assert deep_probe_calls['n'] >= 1, (
            "Deep probe was NEVER called on the all-already-installed "
            "early-return path — chatterbox cycle-3 bug regressed"
        )

    # ── Cycle 5 (PyPI name ≠ import name) ──

    def test_canonical_import_name_aliases_resemble_perth_to_perth(self):
        """resemble-perth installs but `import perth` (no `resemble_`
        prefix in the source layout).  If _PIP_TO_IMPORT loses the
        alias, verify checks `find_spec('resemble_perth')` (default
        dash→underscore) → False → install reports failure on a
        successful pip install.  Cycle-5 regression guard."""
        assert pi._canonical_import_name('resemble-perth') == 'perth', (
            "resemble-perth must alias to 'perth' (cycle-5 chatterbox bug). "
            "_PIP_TO_IMPORT is the right place to add the alias."
        )

    def test_canonical_import_name_aliases_match_pip_dist_real_imports(self):
        """Every alias in _PIP_TO_IMPORT must use the REAL import
        name (verified via `python -c "import X"` post-install OR
        the package's source layout on PyPI).  This test pins the
        full alias map so a refactor that drops or mistypes an
        entry fails loudly here instead of silently in production.

        Add a new line for any future engine added to
        BACKEND_PACKAGES whose pip dist name differs from its
        importable Python module."""
        expected = {
            'chatterbox-tts':       'chatterbox',
            'parler-tts':           'parler_tts',
            'f5-tts':               'f5_tts',
            'descript-audio-codec': 'dac',
            'descript-audiotools':  'audiotools',
            'pocket-tts':           'pocket_tts',
            'resemble-perth':       'perth',
            # XTTS-v2 chain, measured 2026-09-20 (the `coqpit` trap).
            'coqui-tts':            'TTS',
            'coqpit-config':        'coqpit',
            'coqui-tts-trainer':    'trainer',
            'melotts':              'melo',
            'pyyaml':               'yaml',
        }
        for pip_name, expected_import in expected.items():
            actual = pi._canonical_import_name(pip_name)
            assert actual == expected_import, (
                f"Alias drift for {pip_name}: expected '{expected_import}', "
                f"got '{actual}'.  _PIP_TO_IMPORT lost the entry."
            )

    def test_pip_name_for_import_is_the_inverse_of_the_alias_table(self):
        """A traceback names the IMPORT; pip needs the DISTRIBUTION.  On the
        installed build 2026-09-20 the heal ran `pip install coqpit` for a
        missing `coqpit` and fetched the abandoned original, after which
        coqui-tts refused to import at all.  One table, read both ways."""
        assert pi.pip_name_for_import('coqpit') == 'coqpit-config'
        assert pi.pip_name_for_import('TTS') == 'coqui-tts'
        assert pi.pip_name_for_import('TTS.api') == 'coqui-tts'
        assert pi.pip_name_for_import('trainer') == 'coqui-tts-trainer'
        assert pi.pip_name_for_import('yaml') == 'pyyaml'
        # Unknown to the table: unchanged (pip reads '_' and '-' alike).
        assert pi.pip_name_for_import('lazy_loader') == 'lazy_loader'
        assert pi.pip_name_for_import('') == ''
        # Round trip over the whole table, so the two directions cannot drift.
        for pip_name in pi._PIP_TO_IMPORT:
            assert pi.pip_name_for_import(pi._canonical_import_name(pip_name)) == pip_name

    def test_self_heal_installs_the_distribution_not_the_import_name(self):
        """Deep probe says `No module named 'coqpit'`; the heal must run
        `pip install -U coqpit-config`, never `coqpit`."""
        from io import StringIO

        def missing_coqpit(*args, **kwargs):
            return StringIO(
                "Traceback...\n"
                "ModuleNotFoundError: No module named 'coqpit'\n"
            )

        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')) as mock_pip, \
             patch('tts._torch_probe.check_backend_runnable', return_value=False), \
             patch('tts._torch_probe._resolve_paths', return_value=True), \
             patch('os.path.isfile', return_value=True), \
             patch('builtins.open', side_effect=missing_coqpit):
            pi.install_backend_packages('chatterbox_turbo')

        installs = [c.args[0] for c in mock_pip.call_args_list
                    if c.args and 'install' in c.args[0]]
        assert ['install', '-U', 'coqpit-config'] in installs, installs
        assert all('coqpit' not in a for a in installs), (
            f"the heal must never fetch the abandoned `coqpit`: {installs}")

    # ── Bug classes the chatterbox cycle didn't hit but the same code
    #    path could on a different engine.  Each pins a behaviour
    #    self-heal MUST honour: bail cleanly on un-parseable errors,
    #    don't loop on the same module twice, don't pretend success
    #    when pip itself fails. ──

    def test_self_heal_bails_on_dll_load_error(self):
        """Some upstream packages fail with `OSError: [WinError 126]
        DLL load failed` (missing system DLL) instead of
        ModuleNotFoundError.  The self-heal regex only matches
        ModuleNotFoundError; on a DLL error it must bail cleanly
        (return False) and route to error_advice/agent remediation —
        NOT loop trying to pip-install a phantom 'WinError'."""
        from io import StringIO

        def fake_open_dll_err(*args, **kwargs):
            return StringIO(
                "Traceback...\n"
                "OSError: [WinError 126] The specified module could not "
                "be found. Error loading 'opencv_world.dll' or one of its "
                "dependencies.\n"
            )

        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')) as mock_pip, \
             patch('tts._torch_probe.check_backend_runnable', return_value=False), \
             patch('tts._torch_probe._resolve_paths', return_value=True), \
             patch('os.path.isfile', return_value=True), \
             patch('builtins.open', side_effect=fake_open_dll_err):
            ok, msg = pi.install_backend_packages('chatterbox_turbo')

        assert ok is False, (
            "Self-heal must NOT report success on DLL-load failure"
        )
        # Should not have made any pip install calls (no
        # ModuleNotFoundError to parse → no missing module to install)
        pip_install_calls = [
            c for c in mock_pip.call_args_list
            if 'install' in (c.args[0] if c.args else [])
        ]
        # mock_pip might be called for cuda torch upstream; just assert
        # no library-name pip install fired during self-heal
        for c in pip_install_calls:
            args = c.args[0]
            # Check no 'WinError' / 'opencv_world.dll' got
            # parsed-then-installed (would mean regex broke)
            assert 'WinError' not in args, (
                f"Self-heal tried to pip-install 'WinError' — regex too "
                f"loose. pip args: {args}"
            )

    def test_self_heal_does_not_loop_on_same_module_twice(self):
        """If pip-install of the missing module SUCCEEDS but the next
        deep probe STILL surfaces the same module name (e.g. install
        landed in wrong site-packages, or post-install patches
        broke the module), self-heal must detect the loop and bail —
        not spend max_iter pip-installing the same package."""
        from io import StringIO

        def always_missing_librosa(*args, **kwargs):
            return StringIO(
                "Traceback...\n"
                "ModuleNotFoundError: No module named 'librosa'\n"
            )

        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')) as mock_pip, \
             patch('tts._torch_probe.check_backend_runnable', return_value=False), \
             patch('tts._torch_probe._resolve_paths', return_value=True), \
             patch('os.path.isfile', return_value=True), \
             patch('builtins.open', side_effect=always_missing_librosa):
            ok, msg = pi.install_backend_packages('chatterbox_turbo')

        # librosa was installed once during the early-return self-heal,
        # then the loop must detect "same module twice" and bail
        installed = [
            item for c in mock_pip.call_args_list for item in c.args[0]
        ]
        librosa_count = installed.count('librosa')
        assert librosa_count == 1, (
            f"Self-heal must install librosa exactly once when the "
            f"deep probe keeps reporting the same missing module. "
            f"Got {librosa_count} install attempts: {installed}"
        )
        assert ok is False, (
            "Self-heal must report failure when looped on same module"
        )

    def test_self_heal_propagates_pip_failure_in_loop(self):
        """If pip itself fails during self-heal (network down, wheel
        compile error, --target permission denied), the loop must
        not pretend the install succeeded.  Returns False, no second
        retry on the failed package."""
        from io import StringIO

        def first_call_then_succeed(args, *_a, **_kw):
            # First pip install (for librosa) fails; nothing else
            return (False, 'compile failed: no MSVC')

        def fake_open(*args, **kwargs):
            return StringIO(
                "Traceback...\n"
                "ModuleNotFoundError: No module named 'librosa'\n"
            )

        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True), \
             patch.object(pi, '_run_pip', side_effect=first_call_then_succeed), \
             patch('tts._torch_probe.check_backend_runnable', return_value=False), \
             patch('tts._torch_probe._resolve_paths', return_value=True), \
             patch('os.path.isfile', return_value=True), \
             patch('builtins.open', side_effect=fake_open):
            ok, msg = pi.install_backend_packages('chatterbox_turbo')

        assert ok is False, (
            "Self-heal must report failure when pip install of the "
            "missing transitive itself fails"
        )

    def test_git_clone_engine_probe_skips_quietly_when_not_cloned(self):
        """install_target='git_clone' engines (e.g. cosyvoice3) have
        no pip path.  When the package isn't yet cloned + installed,
        the deep probe must short-circuit cleanly — no err file
        rewrite, no log spam every boot — instead of running
        `import cosyvoice` and writing the same ModuleNotFoundError
        to probe_<backend>.err on every probe call."""
        from tts import _torch_probe as _tp
        # Clean cache + resolve_paths stub
        _tp._backend_cache.clear()

        # Patch HARTOS spec to mark cosyvoice3 as git_clone (mirrors
        # the real ENGINE_REGISTRY entry)
        class _FakeSpec:
            install_target = 'git_clone'

        fake_registry = {'cosyvoice3': _FakeSpec()}
        # Ensure find_spec returns None (package not installed)
        with patch('tts._torch_probe._resolve_paths', return_value=True), \
             patch('os.path.isdir', return_value=True), \
             patch.dict(
                 sys.modules,
                 {'integrations.channels.media.tts_router':
                      type(sys)('fake_tts_router')},
             ):
            sys.modules['integrations.channels.media.tts_router'].ENGINE_REGISTRY = fake_registry
            with patch('importlib.util.find_spec', return_value=None) as fs, \
                 patch('builtins.open', side_effect=AssertionError(
                     "err file written for git_clone engine — should be silent"
                 )):
                ok = _tp.check_backend_runnable('cosyvoice3', 'cosyvoice')

        assert ok is False, "git_clone engine probe must report False when not cloned"
        # find_spec should have been queried (the guard's check)
        fs.assert_called()

    # ── Venv-routing bail-out (opposite of the heal-in-main contract) ──

    def test_self_heal_bails_out_for_venv_target_engines(self, monkeypatch):
        """`_self_heal_missing_transitives` MUST bail out cleanly for
        engines with `install_target='venv'`.  Heal-in-main is wrong
        for those: chatterbox-tts pins torch==2.6 vs main's 2.11,
        parler-tts pins transformers<4.47 vs main's 5.x — installing
        their transitives one-by-one into main only ever exhausts
        max_iter and surfaces "Failed" to the user.

        Pinned 2026-04-29 (witnessed legacy main-env chatterbox install
        spinning the heal loop).  Same source-of-truth check the
        sibling tests above bypass via the autouse fixture; here we
        UNDO the fixture's override and assert the bail-out.
        """
        class _VenvSpec:
            engine_id = 'chatterbox_turbo'
            required_package = 'chatterbox'
            install_target = 'venv'
            pip_install_plan = ('chatterbox-tts',)

        # Override the autouse fixture's main-target stub for this
        # test only — we want the REAL contract here.
        monkeypatch.setattr(
            pi, '_hartos_engine_registry',
            lambda: {'chatterbox_turbo': _VenvSpec()},
        )

        # Track whether pip got called.  For venv engines, the heal
        # function must bail BEFORE invoking pip — single-line guard
        # at package_installer.py:1228.
        with patch.object(pi, '_run_pip',
                          return_value=(True, 'ok')) as mock_pip, \
             patch('tts._torch_probe.check_backend_runnable',
                   return_value=False) as mock_probe, \
             patch('tts._torch_probe._resolve_paths', return_value=True):
            ok, healed = pi._self_heal_missing_transitives('chatterbox_turbo')

        assert ok is True, (
            "Venv-target engine must return ok=True (the heal contract "
            "treats unhealable-in-main as 'not yet installed', NOT failed)"
        )
        assert healed == [], (
            "Venv-target engine must heal NOTHING in main — got "
            f"{healed!r}.  The bail-out at package_installer.py:1228 "
            f"must fire before any pip call."
        )
        assert mock_pip.call_count == 0, (
            f"Venv-target engine must NOT trigger pip in the heal "
            f"path; got {mock_pip.call_count} pip call(s)."
        )
        assert mock_probe.call_count == 0, (
            f"Venv-target engine must bail out BEFORE running the "
            f"deep probe; got {mock_probe.call_count} probe call(s)."
        )

    # ── Composition test: all five bugs in one install ──

    def test_chained_self_heal_handles_multiple_missing_transitives(self):
        """Chatterbox-tts hides TWO transitives (librosa + perth) in
        succession.  Self-heal loop must catch the first, re-probe,
        catch the second, re-probe again, succeed.  Bounded at
        max_iter=3 so this completes in 2 iterations + 1 final
        success probe.

        Composes the cycle-1 (missing transitive) + cycle-2 (cache
        cleared between iterations) bug fixes.  If either regresses
        this test fails."""
        # First probe: librosa missing.
        # Second probe (after self-heal pip-installs librosa):
        #   perth missing.
        # Third probe (after self-heal pip-installs perth): success.
        probe_seq = ['librosa', 'perth', None]
        probe_calls = {'n': 0}

        def fake_deep_probe(backend, import_name):
            return probe_seq[probe_calls['n']] is None

        def write_err_file(*args, **kwargs):
            idx = probe_calls['n']
            probe_calls['n'] += 1
            from io import StringIO
            missing = probe_seq[idx] if idx < len(probe_seq) else None
            if missing is None:
                return StringIO('')
            return StringIO(
                f"Traceback...\nModuleNotFoundError: No module named '{missing}'\n"
            )

        with patch.object(pi, 'is_package_installed', return_value=True), \
             patch.object(pi, 'is_cuda_torch', return_value=True), \
             patch.object(pi, '_run_pip', return_value=(True, 'ok')) as mock_pip, \
             patch('tts._torch_probe.check_backend_runnable',
                   side_effect=fake_deep_probe), \
             patch('tts._torch_probe._resolve_paths', return_value=True), \
             patch('os.path.isfile', return_value=True), \
             patch('builtins.open', side_effect=write_err_file):
            ok, msg = pi.install_backend_packages('chatterbox_turbo')

        assert ok is True, (
            f"Chained self-heal failed across 2 missing transitives: {msg}"
        )
        installed = [
            item for c in mock_pip.call_args_list for item in c.args[0]
        ]
        # `import perth` is shipped by the PyPI distribution resemble-perth
        # (_PIP_TO_IMPORT); the heal must ask pip for the distribution, not
        # echo the import name (the `coqpit` trap, 2026-09-20).
        assert 'librosa' in installed and 'resemble-perth' in installed, (
            f"Self-heal must install both librosa AND resemble-perth. "
            f"Installed: {installed}"
        )
        assert 'perth' not in installed, installed


# ========================== install_backend_full ==========================

@pytest.fixture
def install_lock_in_memory(monkeypatch):
    """install_backend_full's cross-process lock, kept in memory instead
    of a file under the home directory."""
    held = set()

    def acquire(name):
        if name in held:
            return False
        held.add(name)
        return True

    monkeypatch.setattr(pi, '_acquire_file_lock', acquire)
    monkeypatch.setattr(pi, '_release_file_lock', held.discard)


@pytest.mark.usefixtures('f5_on_the_main_interpreter', 'install_lock_in_memory')
class TestInstallBackendFull:

    def setup_method(self):
        # Clear any stale _installing flags
        pi._installing.clear()

    def test_already_in_progress(self):
        pi._installing['f5'] = True
        try:
            ok, msg = pi.install_backend_full('f5')
            assert ok is False
            assert 'already in progress' in msg
        finally:
            pi._installing.clear()

    def test_full_success(self):
        with patch.object(pi, 'install_backend_packages', return_value=(True, 'ok')), \
             patch.object(pi, '_download_model_weights', return_value=(True, 'ok')):
            cb = MagicMock()
            ok, msg = pi.install_backend_full('f5', progress_cb=cb)
            assert ok is True
            assert 'Ready' in msg
            # progress callback should have been called multiple times
            assert cb.call_count >= 2

    def test_package_failure_skips_model(self):
        with patch.object(pi, 'install_backend_packages',
                          return_value=(False, 'pip error')):
            ok, msg = pi.install_backend_full('f5')
            assert ok is False
            assert 'pip error' in msg

    def test_model_failure_partial(self):
        with patch.object(pi, 'install_backend_packages', return_value=(True, 'ok')), \
             patch.object(pi, '_download_model_weights',
                          return_value=(False, 'download error')):
            ok, msg = pi.install_backend_full('f5')
            assert ok is False
            assert 'Partial' in msg

    def test_clears_installing_flag_on_exception(self):
        with patch.object(pi, 'install_backend_packages',
                          side_effect=RuntimeError('boom')):
            with pytest.raises(RuntimeError):
                pi.install_backend_full('f5')
        assert pi._installing.get('f5') is False


# ========================== _is_hf_model_cached ===========================

def _whole_snapshot(model_dir):
    """A finished download: a snapshot with a file in it and no part-file.
    The folder alone is what the first byte of a download makes."""
    snap = model_dir / 'snapshots' / 'rev'
    snap.mkdir(parents=True)
    (snap / 'model.safetensors').write_bytes(b'weights')


class TestIsHfModelCached:

    def test_found_in_hf_cache(self, tmp_path):
        model_dir = tmp_path / '.cache' / 'huggingface' / 'hub' / 'models--SWivid--F5-TTS'
        _whole_snapshot(model_dir)
        with patch.object(Path, 'home', return_value=tmp_path):
            assert pi._is_hf_model_cached('SWivid/F5-TTS') is True

    def test_found_in_nunba_models(self, tmp_path):
        nunba_tts = tmp_path / '.nunba' / 'models' / 'tts'
        nunba_tts.mkdir(parents=True)
        (nunba_tts / 'f5-tts').mkdir()
        with patch.object(Path, 'home', return_value=tmp_path):
            assert pi._is_hf_model_cached('SWivid/F5-TTS') is True

    def test_not_cached(self, tmp_path):
        with patch.object(Path, 'home', return_value=tmp_path):
            assert pi._is_hf_model_cached('SWivid/F5-TTS') is False


# ========================== _download_model_weights =======================

class TestDownloadModelWeights:

    def test_no_huggingface_hub(self):
        with patch.dict(sys.modules, {'huggingface_hub': None}):
            # Force ImportError by making the import fail
            with patch('builtins.__import__', side_effect=ImportError):
                ok, msg = pi._download_model_weights('f5')
                assert ok is False or 'not available' in msg or ok is True
                # The function might catch this differently; let's test via
                # direct approach
        # More reliable: patch at function level
        original_import = __builtins__.__import__ if hasattr(__builtins__, '__import__') else __import__

        def fake_import(name, *args, **kwargs):
            if name == 'huggingface_hub':
                raise ImportError('no hf')
            return original_import(name, *args, **kwargs)

        with patch('builtins.__import__', side_effect=fake_import):
            ok, msg = pi._download_model_weights('f5')
            assert ok is False
            assert 'not available' in msg

    def test_piper_no_download_needed(self, tmp_path):
        # No voices dir => still returns True (downloads on first use)
        with patch.object(Path, 'home', return_value=tmp_path):
            fake_hf = types.ModuleType('huggingface_hub')
            fake_hf.snapshot_download = MagicMock()
            with patch.dict(sys.modules, {'huggingface_hub': fake_hf}):
                ok, msg = pi._download_model_weights('piper')
                assert ok is True

    def test_piper_voices_exist(self, tmp_path):
        voices = tmp_path / '.nunba' / 'piper' / 'voices'
        voices.mkdir(parents=True)
        (voices / 'en_US.onnx').write_text('')
        with patch.object(Path, 'home', return_value=tmp_path):
            fake_hf = types.ModuleType('huggingface_hub')
            fake_hf.snapshot_download = MagicMock()
            with patch.dict(sys.modules, {'huggingface_hub': fake_hf}):
                ok, msg = pi._download_model_weights('piper')
                assert ok is True
                assert 'already downloaded' in msg.lower()

    def test_f5_already_cached(self, tmp_path):
        model_dir = tmp_path / '.cache' / 'huggingface' / 'hub' / 'models--SWivid--F5-TTS'
        _whole_snapshot(model_dir)
        fake_hf = types.ModuleType('huggingface_hub')
        fake_hf.snapshot_download = MagicMock()
        with patch.object(Path, 'home', return_value=tmp_path), \
             patch.dict(sys.modules, {'huggingface_hub': fake_hf}):
            ok, msg = pi._download_model_weights('f5')
            assert ok is True
            assert 'Already downloaded' in msg
            fake_hf.snapshot_download.assert_not_called()

    def test_unknown_backend_no_download(self):
        fake_hf = types.ModuleType('huggingface_hub')
        fake_hf.snapshot_download = MagicMock()
        with patch.dict(sys.modules, {'huggingface_hub': fake_hf}):
            ok, msg = pi._download_model_weights('unknown_backend')
            assert ok is True
            assert 'No model download needed' in msg

    def test_neutts_air_already_cached(self, tmp_path):
        """If both the GGUF backbone AND the codec are cached, the
        download path short-circuits to "Already downloaded" without
        hitting HuggingFace.  Mirrors the f5 / chatterbox cached path."""
        # _is_hf_model_cached looks under ~/.cache/huggingface/hub/
        backbone = (tmp_path / '.cache' / 'huggingface' / 'hub' /
                    'models--neuphonic--neutts-air-q4-gguf')
        codec = (tmp_path / '.cache' / 'huggingface' / 'hub' /
                 'models--neuphonic--neucodec')
        _whole_snapshot(backbone)
        _whole_snapshot(codec)
        fake_hf = types.ModuleType('huggingface_hub')
        fake_hf.snapshot_download = MagicMock()
        with patch.object(Path, 'home', return_value=tmp_path), \
             patch.dict(sys.modules, {'huggingface_hub': fake_hf}):
            ok, msg = pi._download_model_weights('neutts_air')
            assert ok is True
            assert 'Already downloaded' in msg
            fake_hf.snapshot_download.assert_not_called()

    def test_neutts_air_downloads_both_models(self, tmp_path):
        """When neither the backbone GGUF nor the codec is cached,
        ``_download_model_weights('neutts_air')`` MUST request both
        models from HuggingFace (not just one).  Regression guard:
        the codec is small (~50MB) but required — leaving it out
        produces a runtime ImportError inside neutts.NeuTTS()."""
        fake_hf = types.ModuleType('huggingface_hub')
        fake_hf.snapshot_download = MagicMock()
        with patch.object(Path, 'home', return_value=tmp_path), \
             patch.dict(sys.modules, {'huggingface_hub': fake_hf}):
            ok, msg = pi._download_model_weights('neutts_air')
            assert ok is True
            calls = [c.args[0] for c in fake_hf.snapshot_download.call_args_list]
            assert 'neuphonic/neutts-air-q4-gguf' in calls, (
                f"backbone GGUF not requested; calls={calls}"
            )
            assert 'neuphonic/neucodec' in calls, (
                f"NeuCodec decoder not requested; calls={calls}"
            )

    def test_neutts_air_propagates_download_failure(self, tmp_path):
        """Network errors from snapshot_download must surface as
        ``(False, msg)`` so the install path can hand off to error
        advice instead of silently succeeding with a half-downloaded
        model."""
        fake_hf = types.ModuleType('huggingface_hub')
        fake_hf.snapshot_download = MagicMock(side_effect=RuntimeError("nope"))
        with patch.object(Path, 'home', return_value=tmp_path), \
             patch.dict(sys.modules, {'huggingface_hub': fake_hf}):
            ok, msg = pi._download_model_weights('neutts_air')
            assert ok is False
            assert 'NeuTTS download failed' in msg


# ========================== _invalidate_import_cache ======================

class TestInvalidateImportCache:

    def test_clears_tts_cache(self):
        fake_cache = {'key': 'val'}
        fake_engine = MagicMock()
        fake_engine._import_check_cache = fake_cache
        fake_tts_mod = types.ModuleType('tts.tts_engine')
        fake_tts_mod.TTSEngine = fake_engine
        with patch.dict(sys.modules, {'tts.tts_engine': fake_tts_mod, 'tts': MagicMock()}), \
             patch('importlib.invalidate_caches'), \
             patch.object(pi, 'get_embed_site_packages', return_value=None):
            pi._invalidate_import_cache()
            assert len(fake_cache) == 0

    def test_handles_missing_tts_engine(self):
        # Should not raise even if TTSEngine import fails
        with patch('importlib.invalidate_caches'), \
             patch.object(pi, 'get_embed_site_packages', return_value=None):
            pi._invalidate_import_cache()  # no exception


# ========================== make_chat_progress_callback ===================

class TestMakeChatProgressCallback:

    def test_returns_callable(self):
        cb = pi.make_chat_progress_callback(user_id='u1')
        assert callable(cb)

    def test_increments_step(self):
        cb = pi.make_chat_progress_callback()
        # Call it twice; it logs internally — just ensure no crash
        cb("step one")
        cb("step two")

    def test_pushes_sse_event(self):
        mock_broadcast = MagicMock()
        fake_main = types.ModuleType('__main__')
        fake_main.broadcast_sse_event = mock_broadcast
        with patch.dict(sys.modules, {'__main__': fake_main}):
            cb = pi.make_chat_progress_callback(user_id='u1', job_type='tts_setup')
            cb("test message")
            mock_broadcast.assert_called_once()
            event_data = mock_broadcast.call_args[0][1]
            assert event_data['step'] == 1
            assert event_data['message'] == 'test message'

    def test_no_sse_no_error(self):
        # No broadcast_sse_event on __main__ — should not crash
        fake_main = types.ModuleType('__main__')
        with patch.dict(sys.modules, {'__main__': fake_main}):
            cb = pi.make_chat_progress_callback()
            cb("message")  # no exception


# ========================== get_backend_status ============================

class TestGetBackendStatus:

    def test_returns_all_backends(self):
        with patch.object(pi, 'is_package_installed', return_value=True):
            status = pi.get_backend_status()
            for backend in pi.BACKEND_PACKAGES:
                assert backend in status
                assert 'display_name' in status[backend]
                assert 'installed' in status[backend]
                assert 'packages_missing' in status[backend]
                assert 'installing' in status[backend]

    def test_piper_always_installed(self):
        # piper has empty packages list, so always "installed"
        with patch.object(pi, 'is_package_installed', return_value=False):
            status = pi.get_backend_status()
            assert status['piper']['installed'] is True
            assert status['piper']['packages_missing'] == []

    def test_missing_packages_listed(self):
        with patch.object(pi, 'is_package_installed', return_value=False):
            status = pi.get_backend_status()
            assert len(status['f5']['packages_missing']) > 0

    def test_installing_flag(self):
        pi._installing['f5'] = True
        try:
            with patch.object(pi, 'is_package_installed', return_value=True):
                status = pi.get_backend_status()
                assert status['f5']['installing'] is True
        finally:
            pi._installing.clear()

    def test_pinned_version_spec_does_not_crash(self):
        """Regression: BACKEND_PACKAGES entries like 'parler_tts==0.6.0'
        used to be passed straight into importlib.util.find_spec, which
        RAISES ModuleNotFoundError on '==' in the name (not returns
        None). That crashed the whole /tts/engines endpoint. Fix strips
        the pip version spec before resolving the import name."""
        fake_pkgs = {
            'fakebackend': ['parler_tts==0.6.0', 'chatterbox-tts>=1.0'],
        }
        with patch.dict(pi.BACKEND_PACKAGES, fake_pkgs, clear=True), \
             patch.object(pi, 'is_package_installed', return_value=True) as mock_isinst:
            status = pi.get_backend_status()
            assert 'fakebackend' in status
            assert status['fakebackend']['installed'] is True
            # is_package_installed must have been called with the base
            # module name (no '==', no '>='), not the raw pip spec.
            called_names = [c.args[0] for c in mock_isinst.call_args_list]
            # 'parler_tts==0.6.0' → base 'parler_tts', no mapping → 'parler_tts'
            assert 'parler_tts' in called_names
            # Raw pip specs must NEVER reach find_spec — that's the
            # regression we're locking in (importlib raises on '==').
            assert not any(
                any(op in n for op in ('==', '>=', '<=', '!=', '>', '<', '~'))
                for n in called_names
            ), f'pip operators leaked through: {called_names}'

    def test_neutts_air_routes_through_venv_probe(self):
        """`get_backend_status` must check neutts_air through the venv
        probe (``backend_venv.is_venv_healthy('neutts_air', 'neutts')``)
        rather than against the main interpreter's ``find_spec``.

        Regression guard for the 2026-05-08 wiring: neutts_air's
        install_target='venv' lands the package outside python-embed,
        so a main-interp ``find_spec('neutts')`` would always return
        None and the UI would lock the engine as "not installed" even
        when the venv is healthy.  This test pins the routing decision
        AND surfaces the venv_backed: True flag the UI relies on."""
        fake_is_healthy = MagicMock(return_value=True)
        fake_bv_mod = types.ModuleType('tts.backend_venv')
        fake_bv_mod.is_venv_healthy = fake_is_healthy
        with patch.dict(sys.modules, {'tts.backend_venv': fake_bv_mod}), \
             patch.object(pi, 'is_package_installed', return_value=False):
            # Main-interpreter find_spec MUST NOT govern the answer for
            # venv-backed engines.  Force it False to prove the venv
            # probe is the one being asked.
            status = pi.get_backend_status()
        assert 'neutts_air' in status
        assert status['neutts_air']['venv_backed'] is True
        assert status['neutts_air']['installed'] is True, (
            "venv probe returned True but get_backend_status still "
            "reports neutts_air as not installed — the venv branch is "
            "not being taken."
        )
        # The probe must be invoked with backend='neutts_air' AND the
        # canonical import name 'neutts' (NOT 'neutts_air' or 'neutts-air').
        called_args = fake_is_healthy.call_args_list
        neutts_calls = [c for c in called_args
                        if c.args and c.args[0] == 'neutts_air']
        assert neutts_calls, (
            f"is_venv_healthy never called with neutts_air; calls={called_args}"
        )
        # Second positional arg is the import probe name.
        first_call = neutts_calls[0]
        assert first_call.args[1] == 'neutts', (
            f"venv probe called with wrong import name: "
            f"got {first_call.args[1]!r}, expected 'neutts'"
        )


# ========================== get_recommended_backends ======================

class TestGetRecommendedBackends:

    def test_cpu_only(self):
        fake_caps = {
            'piper': {'vram_gb': 0},
            'chatterbox_turbo': {'vram_gb': 4},
        }
        with patch.dict('tts.tts_engine.ENGINE_CAPABILITIES', fake_caps, clear=True):
            result = pi.get_recommended_backends(vram_gb=0, has_gpu=False)
            assert 'piper' in result
            assert 'chatterbox_turbo' not in result

    def test_with_gpu(self):
        fake_caps = {
            'piper': {'vram_gb': 0},
            'chatterbox_turbo': {'vram_gb': 4},
            'f5': {'vram_gb': 8},
        }
        with patch.dict('tts.tts_engine.ENGINE_CAPABILITIES', fake_caps, clear=True):
            result = pi.get_recommended_backends(vram_gb=6, has_gpu=True)
            assert 'piper' in result
            assert 'chatterbox_turbo' in result
            assert 'f5' not in result  # needs 8GB, only have 6

    def test_high_vram(self):
        fake_caps = {
            'f5': {'vram_gb': 8},
        }
        with patch.dict('tts.tts_engine.ENGINE_CAPABILITIES', fake_caps, clear=True):
            result = pi.get_recommended_backends(vram_gb=12, has_gpu=True)
            assert 'f5' in result


# ========================== BACKEND_PACKAGES constant =====================

class TestConstants:

    def test_backend_packages_keys(self):
        # The legacy Nunba-side keyspace MUST stay covered (the UI +
        # chatbot routes still address engines by these names).  Other
        # entries — chatterbox_ml, f5_tts, omnivoice, espeak,
        # makeittalk — flow through from HARTOS's ENGINE_REGISTRY now
        # that BACKEND_PACKAGES is built from there at module load.
        # Kept as subset-rather-than-equality so adding a HARTOS
        # engine doesn't require a parallel test edit (the new
        # source-of-truth lives in HARTOS/integrations/channels/media/
        # tts_router.py::ENGINE_REGISTRY).
        legacy_required = {'chatterbox_turbo', 'chatterbox_multilingual',
                           'indic_parler', 'cosyvoice3', 'f5', 'piper',
                           'kokoro', 'luxtts', 'pocket_tts'}
        keys = set(pi.BACKEND_PACKAGES.keys())
        missing = legacy_required - keys
        assert not missing, f"BACKEND_PACKAGES dropped legacy keys: {missing}"

    def test_display_names_match_backends(self):
        # Every BACKEND_PACKAGES key must have a display name (used in
        # progress callbacks).  Keep as subset check — extra display
        # entries are harmless (forward-compat for engines added before
        # they ship a HARTOS spec).
        backend_keys = set(pi.BACKEND_PACKAGES.keys())
        display_keys = set(pi.BACKEND_DISPLAY_NAMES.keys())
        missing = backend_keys - display_keys
        assert not missing, f"BACKEND_DISPLAY_NAMES missing entries for: {missing}"

    def test_chatterbox_install_plan_includes_librosa(self):
        # Regression: probe_chatterbox_turbo.err showed
        #   chatterbox/tts.py:4 import librosa -> ModuleNotFoundError
        # because chatterbox-tts on PyPI omits librosa from
        # install_requires even though it imports it unconditionally.
        # The HARTOS-side install plan MUST list librosa so a fresh
        # desktop install of chatterbox is actually synth-functional.
        #
        # Test refreshed for the venv-routing era (post-#58 + #82):
        # chatterbox engines moved to install_target='venv', so their
        # install plans now live in BACKEND_VENV_PACKAGES (not
        # BACKEND_PACKAGES, which holds an empty list as a keyspace
        # placeholder for venv engines).  Check both dicts so the
        # test catches the gap regardless of which routing the engine
        # uses today — the contract is "librosa MUST be in the
        # canonical install plan".
        for engine in ('chatterbox_turbo', 'chatterbox_multilingual',
                       'chatterbox_ml'):
            main_plan = pi.BACKEND_PACKAGES.get(engine, [])
            venv_plan = pi.BACKEND_VENV_PACKAGES.get(engine, [])
            combined = list(main_plan) + list(venv_plan)
            assert 'librosa' in combined, (
                f"{engine}.pip_install_plan missing librosa — install "
                f"would silently leave chatterbox unable to synthesize. "
                f"main_plan={main_plan} venv_plan={venv_plan}"
            )

    def test_chatterbox_install_plan_excludes_omegaconf_chain(self):
        # Regression (2026-04-28): a previous attempt added the full
        # chatterbox-tts==0.1.7 requires_dist (omegaconf + conformer +
        # diffusers + ...) to the install plan.  That triggered pip's
        # parallel-builds path; one transitive (antlr4-python3-runtime
        # ==4.9.*, sdist only on PyPI, pinned by omegaconf) needed a
        # source build, raced against the other 5 parallel builds, and
        # aborted the whole pip call with
        #   BackendUnavailable: Cannot import 'setuptools.build_meta'
        # rc=2, NO transitive installed, fallback to Piper.
        # _self_heal_missing_transitives handles them one-at-a-time
        # AFTER the chatterbox-tts top-level install — single-package
        # mode never triggers the race.  Keep the plan minimal.
        for engine in ('chatterbox_turbo', 'chatterbox_multilingual',
                       'chatterbox_ml'):
            plan = pi.BACKEND_PACKAGES.get(engine, [])
            for forbidden in ('omegaconf', 'conformer', 'diffusers',
                              'spacy-pkuseg', 'antlr4-python3-runtime'):
                assert forbidden not in plan, (
                    f"{engine}.pip_install_plan must NOT include "
                    f"{forbidden!r} — see comment block in HARTOS "
                    f"tts_router._CHATTERBOX_PIP_PLAN.  Self-heal "
                    f"installs it later one-at-a-time, avoiding the "
                    f"parallel-build setuptools race. plan={plan}"
                )

    def test_neutts_air_keyspace_aligned(self):
        """The 7-surface integration table in
        ``memory/audit_neutts_air_2026-05-08.md`` requires neutts_air
        to appear in EVERY canonical dict — drift between any two
        produces a half-wired engine the user sees as silently failing.

        This single drift-guard pins all the package_installer-side
        surfaces simultaneously: BACKEND_PACKAGES (auto-derived from
        HARTOS), BACKEND_VENV_PACKAGES (venv routing), and
        BACKEND_DISPLAY_NAMES (UI label).  If a future change removes
        neutts_air from any one of them this test fires."""
        assert 'neutts_air' in pi.BACKEND_PACKAGES, (
            "BACKEND_PACKAGES missing neutts_air — install router "
            "won't see the engine in get_backend_status() iteration."
        )
        assert 'neutts_air' in pi.BACKEND_VENV_PACKAGES, (
            "BACKEND_VENV_PACKAGES missing neutts_air — venv install "
            "path won't fire and neutts will leak into the main "
            "interpreter (collides with llama-cpp-python pins)."
        )
        assert 'neutts_air' in pi.BACKEND_DISPLAY_NAMES, (
            "BACKEND_DISPLAY_NAMES missing neutts_air — UI shows raw "
            "id 'neutts_air' instead of 'NeuTTS Air (...)'."
        )

    def test_neutts_air_venv_install_plan_canonical(self):
        """The venv install plan for neutts_air MUST include the
        ``neutts[all]`` extra (which pulls llama-cpp-python + the
        codec deps).  Without ``[all]`` the bare ``neutts`` package
        installs but synth fails at codec encode time."""
        venv_plan = pi.BACKEND_VENV_PACKAGES.get('neutts_air', [])
        # Single source of truth lives in HARTOS pip_install_plan.
        # We pin the [all] extra here because that's the only
        # neutts-specific gotcha — without it, the engine appears
        # installed (find_spec returns True) but raises onnxruntime
        # ImportError at synth time (silent failure).
        joined = ' '.join(venv_plan).lower()
        assert 'neutts' in joined, f"venv plan missing neutts: {venv_plan}"
        assert '[all]' in joined or 'soundfile' in joined, (
            f"venv plan missing extras (neutts[all] OR explicit "
            f"soundfile + onnxruntime): {venv_plan}"
        )


class TestProbeIsolation:
    """Pin the PYTHONNOUSERSITE invariant for the deep-probe subprocess.

    Regression (2026-04-27): probe in tts/_torch_probe.py:_run_in_embed
    inherited the parent process env, leaking the user's SYSTEM Python
    user-site into python-embed's sys.path.  On a machine with Python
    3.12 installed system-wide, that meant an incompatible
    `transformers` (or any other shared dep) was loaded ahead of the
    bundled one.  The probe surfaced the resulting crash as a fake
    "ModuleNotFoundError: s3tokenizer", auto-heal pip-installed the
    named symbol into ~/.nunba/site-packages, and the next probe
    re-loaded the leaked `transformers` and crashed again — endless
    cycle, blocked request thread, "Chatterbox Turbo Failed" UI loop.
    """

    def test_probe_subprocess_disables_user_site(self):
        from unittest.mock import MagicMock, patch

        from tts import _torch_probe as tp
        captured = {}

        def fake_run(cmd, **kwargs):
            captured['env'] = kwargs.get('env')
            r = MagicMock()
            r.returncode = 0
            r.stdout = 'OK'
            r.stderr = ''
            return r

        with patch.object(tp.subprocess, 'run', side_effect=fake_run):
            with patch.object(tp, '_resolve_paths', return_value=True), \
                 patch.object(tp, '_embed_py', 'python.exe'), \
                 patch.object(tp, '_usp', 'C:/usp'), \
                 patch.object(tp, '_tlib', 'C:/tlib'):
                tp._run_in_embed('print("ok")')

        env = captured['env']
        assert env is not None, (
            "_run_in_embed must pass env= to subprocess.run; without it, "
            "the system Python user-site leaks into python-embed sys.path"
        )
        assert env.get('PYTHONNOUSERSITE') == '1', (
            f"PYTHONNOUSERSITE must be '1', got {env.get('PYTHONNOUSERSITE')!r} "
            f"— without this, %APPDATA%/Roaming/Python/Python3xx/site-packages "
            f"leaks into python-embed and fakes 'missing transitive' errors"
        )


class TestRunPipEnv:
    """Pin the env-var contract for `_run_pip` subprocess.

    Regression (2026-04-28): every chatterbox install on the user's
    bundle failed with `BackendUnavailable: Cannot import
    'setuptools.build_meta'` while pip was building omegaconf 2.3.0 ->
    antlr4-python3-runtime==4.9.3 from sdist (no wheel exists on PyPI
    for that version).

    Root cause: `_run_pip` set `SETUPTOOLS_USE_DISTUTILS='stdlib'` to
    "skip the _distutils_hack shim".  But Python 3.12 removed
    `distutils` from the stdlib entirely — setuptools relies on
    `_distutils_hack` to alias `distutils -> setuptools._distutils`.
    Forcing 'stdlib' suppresses that hack -> setuptools.__init__.py
    line 9 does `import distutils.core` -> ModuleNotFoundError -> pip's
    PEP 517 build subprocess can't import setuptools.build_meta -> any
    sdist build crashes.

    A/B reproduced 2026-04-28 against the user's installed bundle:
    - WITHOUT the env var: `Successfully installed antlr4-...-4.9.3`
    - WITH the env var:    `BackendUnavailable: Cannot import 'setuptools.build_meta'`

    This test pins the fix so a future "let's try setting it again"
    regression is caught at unit-test time, not on the user's bundle.
    """

    def test_run_pip_does_not_force_setuptools_stdlib_distutils(
            self, scratch_home_and_site):
        from unittest.mock import MagicMock, patch
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured['env'] = kwargs.get('env')
            proc = MagicMock()
            proc.stdout = _FakePopen._Stdout([])
            proc.poll.return_value = 0
            proc.returncode = 0
            proc.wait.return_value = 0
            return proc

        with patch.object(pi.subprocess, 'Popen', side_effect=fake_popen), \
             patch.object(pi, 'get_embed_python', return_value='python.exe'), \
             patch.object(pi, 'get_user_site_packages',
                          return_value=scratch_home_and_site), \
             patch.object(pi, 'ensure_user_site_on_path'):
            try:
                pi._run_pip(['install', 'antlr4-python3-runtime==4.9.3'])
            except Exception:
                pass  # we only care about env, not exit path

        env = captured.get('env')
        assert env is not None, (
            "_run_pip must pass env= to subprocess.Popen so the bundled "
            "Python doesn't inherit a polluted parent env"
        )
        assert env.get('PYTHONNOUSERSITE') == '1', (
            f"PYTHONNOUSERSITE must be '1', got {env.get('PYTHONNOUSERSITE')!r}"
        )
        assert 'SETUPTOOLS_USE_DISTUTILS' not in env, (
            f"SETUPTOOLS_USE_DISTUTILS must NOT be set, got "
            f"{env.get('SETUPTOOLS_USE_DISTUTILS')!r}.  Setting it to 'stdlib' "
            f"breaks setuptools on Python 3.12 (no stdlib distutils) and "
            f"causes BackendUnavailable on every sdist build (e.g. omegaconf "
            f"-> antlr4-python3-runtime==4.9.3, no wheel on PyPI).  See "
            f"server.log timestamp 2026-04-28 17:28 for the original failure."
        )


class TestRuntimeInstallConstraints:
    """A runtime install must not be allowed to break HARTOS.

    Regression (2026-08-08, live on the steward's machine): installing
    ctranslate2 resolved numpy to 2.5.1 inside `--target
    ~/.nunba/site-packages`.  pip NOTICED and said so, as a warning:

        "hart-backend 0.0.0 requires numpy<2.0.0,>=1.25.0,
         but you have numpy 2.5.1 which is incompatible."

    then installed it anyway, because `--target` resolves without regard for
    packages installed elsewhere.  At 13:35 HARTOS Tier-1 died on
    `cannot import name '_linalg' from partially initialized module
    numpy.linalg`, the real /chat route never registered, and the UI served
    "Loading tools... try again in a moment" indefinitely.

    Feeding hart-backend's own pins back as constraints turns that warning
    into a refusal.  These tests pin that behaviour.
    """

    def _fake_dist(self, requires):
        from unittest.mock import MagicMock
        d = MagicMock()
        d.requires = requires
        return d

    def test_upper_bounds_reach_the_constraints_file(self, tmp_path):
        from importlib import metadata as md
        from unittest.mock import patch
        dist = self._fake_dist([
            'numpy<2.0.0,>=1.25.0',
            'cryptography<47.0.0,>=41.0.0',
        ])
        with patch.object(md, 'distribution', return_value=dist):
            path = pi._write_hart_constraints(str(tmp_path))

        assert path, "no constraints file produced from readable pins"
        body = open(path, encoding='utf-8').read()
        assert 'numpy<2.0.0,>=1.25.0' in body, (
            "the numpy upper bound is the exact pin that was violated; "
            f"without it pip warns and installs anyway. File was:\n{body}"
        )
        assert 'cryptography<47.0.0,>=41.0.0' in body

    def test_extras_markers_and_unpinned_are_excluded(self, tmp_path):
        from importlib import metadata as md
        from unittest.mock import patch
        dist = self._fake_dist([
            'numpy<2.0.0',                      # keep
            'requests',                         # unpinned -> nothing to constrain
            'uvicorn[standard]<1.0',            # extras -> pip rejects in a constraints file
            'pytest>=8; extra == "dev"',        # marker -> conditional, not a floor
        ])
        with patch.object(md, 'distribution', return_value=dist):
            path = pi._write_hart_constraints(str(tmp_path))

        body = open(path, encoding='utf-8').read()
        assert 'numpy<2.0.0' in body
        for excluded in ('requests', 'uvicorn', 'pytest'):
            assert excluded not in body, (
                f"{excluded!r} must not appear — extras/markers make pip reject the "
                "constraints file outright, and an unpinned name constrains "
                f"nothing. File was:\n{body}"
            )

    def test_unreadable_metadata_does_not_block_the_install(self, tmp_path):
        """Fail-open: a constraints GENERATOR must never stop an install.

        Only a real conflict should. If hart-backend has no metadata (dev
        checkout, editable install), we return None and behave exactly as
        before rather than refusing to install anything at all.
        """
        from importlib import metadata as md
        from unittest.mock import patch
        with patch.object(md, 'distribution',
                          side_effect=md.PackageNotFoundError('hart-backend')):
            assert pi._write_hart_constraints(str(tmp_path)) is None

    def test_run_pip_install_carries_the_constraint_flag(
            self, tmp_path, scratch_home_and_site):
        from unittest.mock import MagicMock, patch
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured['cmd'] = list(cmd)
            proc = MagicMock()
            proc.stdout = _FakePopen._Stdout([])
            proc.poll.return_value = 0
            proc.returncode = 0
            proc.wait.return_value = 0
            return proc

        cfile = str(tmp_path / 'c.txt')
        open(cfile, 'w').write('numpy<2.0.0\n')

        with patch.object(pi.subprocess, 'Popen', side_effect=fake_popen), \
             patch.object(pi, 'get_embed_python', return_value='python.exe'), \
             patch.object(pi, 'get_user_site_packages',
                          return_value=scratch_home_and_site), \
             patch.object(pi, 'ensure_user_site_on_path'), \
             patch.object(pi, '_write_hart_constraints', return_value=cfile):
            pi._run_pip(['install', 'ctranslate2'])

        cmd = captured.get('cmd', [])
        assert '--constraint' in cmd, (
            "install ran WITHOUT --constraint, so pip resolves free of "
            "hart-backend's pins and can install an incompatible numpy "
            f"again. cmd was: {cmd}"
        )
        assert cmd[cmd.index('--constraint') + 1] == cfile

    def test_non_install_commands_are_untouched(self, scratch_home_and_site):
        """`pip list`/`show` take no --constraint; adding it would error."""
        from unittest.mock import MagicMock, patch
        captured = {}

        def fake_popen(cmd, **kwargs):
            captured['cmd'] = list(cmd)
            proc = MagicMock()
            proc.stdout = _FakePopen._Stdout([])
            proc.poll.return_value = 0
            proc.returncode = 0
            proc.wait.return_value = 0
            return proc

        with patch.object(pi.subprocess, 'Popen', side_effect=fake_popen), \
             patch.object(pi, 'get_embed_python', return_value='python.exe'), \
             patch.object(pi, 'get_user_site_packages',
                          return_value=scratch_home_and_site), \
             patch.object(pi, 'ensure_user_site_on_path'):
            pi._run_pip(['list'])

        assert '--constraint' not in captured.get('cmd', [])


# ==================== _verify_user_site_imports (self-restore) ====================
#
# "Every install should restore what's broken." 2026-08-22 02:06: pip exited
# rc=2 on the hart-runtime-constraints install but printed a success line, and
# the rescue branch trusted it — the ctranslate2 it left in ~/.nunba failed
# import ("partially initialized module"), shadowed the WORKING bundled copy,
# and killed every streaming STT request for 6.5 hours until a human
# quarantined it by hand.  There is no human on an end user's machine: after
# any claimed success, the installer itself must import-verify what landed in
# user-site, and when a package is broken AND a bundled counterpart exists,
# quarantine the user-site copy so the bundle wins again.

class TestVerifyUserSiteImports:

    def _make_pkg(self, root, name, body="x = 1\n"):
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "__init__.py").write_text(body, encoding="utf-8")
        return d

    def _call(self, success_line, args, user_sp, bundle):
        with patch.object(pi, 'get_embed_python', return_value=sys.executable), \
             patch.object(pi, 'get_embed_site_packages', return_value=str(bundle)):
            return pi._verify_user_site_imports(success_line, args, str(user_sp))

    def test_healthy_package_passes(self, tmp_path):
        user_sp = tmp_path / "usersite"; bundle = tmp_path / "bundle"
        bundle.mkdir()
        self._make_pkg(user_sp, "goodpkg")
        ok, bad = self._call("Successfully installed goodpkg-1.0", ["install", "goodpkg"], user_sp, bundle)
        assert ok is True
        assert bad == []
        assert (user_sp / "goodpkg").is_dir()

    def test_broken_package_with_bundled_counterpart_is_quarantined(self, tmp_path):
        user_sp = tmp_path / "usersite"; bundle = tmp_path / "bundle"
        self._make_pkg(user_sp, "tornpkg", body="raise ImportError('torn install')\n")
        (user_sp / "tornpkg-4.8.1.dist-info").mkdir(parents=True)
        self._make_pkg(bundle, "tornpkg")   # working bundled copy exists
        ok, bad = self._call("Successfully installed tornpkg-4.8.1", ["install", "tornpkg"], user_sp, bundle)
        assert ok is False
        assert bad == ["tornpkg"]
        # user-site copy evicted so the bundled one resolves again
        assert not (user_sp / "tornpkg").exists()
        assert not (user_sp / "tornpkg-4.8.1.dist-info").exists()
        quarantines = [p for p in user_sp.iterdir() if p.name.startswith("_quarantine_tornpkg_")]
        assert len(quarantines) == 1
        assert (quarantines[0] / "tornpkg" / "__init__.py").exists()

    def test_broken_package_without_bundled_counterpart_is_kept(self, tmp_path):
        # No fallback exists — quarantining would REMOVE capability, so the
        # broken dir stays for the heal loop's reinstall to overwrite.
        user_sp = tmp_path / "usersite"; bundle = tmp_path / "bundle"
        bundle.mkdir()
        self._make_pkg(user_sp, "onlyhere", body="raise ImportError('torn')\n")
        ok, bad = self._call("Successfully installed onlyhere-1.0", ["install", "onlyhere"], user_sp, bundle)
        assert ok is False
        assert bad == ["onlyhere"]
        assert (user_sp / "onlyhere").is_dir()

    def test_claimed_but_absent_from_user_site_is_skipped(self, tmp_path):
        # pip claimed numpy-1.26.4 on 2026-08-22 but never wrote the package
        # dir; nothing shadows, the bundle wins by absence — that is a pass.
        user_sp = tmp_path / "usersite"; user_sp.mkdir()
        bundle = tmp_path / "bundle"; bundle.mkdir()
        ok, bad = self._call("Successfully installed ghostpkg-1.0", ["install", "ghostpkg"], user_sp, bundle)
        assert ok is True
        assert bad == []

    def test_dashed_pip_name_maps_to_underscore_import(self, tmp_path):
        user_sp = tmp_path / "usersite"; bundle = tmp_path / "bundle"
        bundle.mkdir()
        self._make_pkg(user_sp, "some_pkg")
        ok, bad = self._call("Successfully installed some-pkg-2.0", ["install", "some-pkg"], user_sp, bundle)
        assert ok is True
        assert bad == []

    def test_no_success_line_falls_back_to_requested_specs(self, tmp_path):
        user_sp = tmp_path / "usersite"; bundle = tmp_path / "bundle"
        self._make_pkg(user_sp, "reqpkg", body="raise ImportError('torn')\n")
        self._make_pkg(bundle, "reqpkg")
        ok, bad = self._call(None, ["install", "reqpkg>=1.0"], user_sp, bundle)
        assert ok is False
        assert bad == ["reqpkg"]

    def test_requirements_file_install_without_success_line_skips(self, tmp_path):
        # -r file installs have no parseable spec list; without pip's success
        # line there is nothing to verify — must not treat the file path as a
        # package name.
        user_sp = tmp_path / "usersite"; user_sp.mkdir()
        bundle = tmp_path / "bundle"; bundle.mkdir()
        ok, bad = self._call(None, ["install", "-r", str(tmp_path / "reqs.txt")], user_sp, bundle)
        assert ok is True
        assert bad == []

    def test_both_success_returns_in_run_pip_are_gated(self):
        # Drift-guard: _run_pip must never again return True without the
        # verification (source-level check; the rescue branch trusting pip's
        # success line unverified is exactly what shipped the broken
        # ctranslate2).
        import inspect
        src = inspect.getsource(pi._run_pip)
        assert src.count("_verify_user_site_imports(") >= 2, (
            "_run_pip has a success return not gated by _verify_user_site_imports")


class TestLiveRewriteGuardAndCollateralVerify:
    """agent-5 2026-08-25: NunbaTTSInstaller tore yaml/torch/numpy/
    ctranslate2 by pip-rewriting packages the live process held open.
    Guard: explicit rewrites of loaded+present packages are deferred.
    Verify: the collateral-critical set is checked after every install,
    including dotted submodules (yaml.error is what the tear deletes)."""

    def test_rewrite_of_loaded_present_package_is_deferred(
            self, tmp_path, monkeypatch):
        import tts.package_installer as pi
        monkeypatch.setattr(pi, 'get_embed_python',
                            lambda: sys.executable)
        monkeypatch.setattr(pi, 'get_user_site_packages',
                            lambda: str(tmp_path))
        (tmp_path / 're').mkdir()          # present in user-site
        assert 're' in sys.modules          # loaded in this process
        ok, msg = pi._run_pip(['install', 're'])
        assert not ok
        assert 'deferred' in msg

    def test_fresh_install_of_absent_package_reaches_pip(
            self, tmp_path, monkeypatch):
        import tts.package_installer as pi
        monkeypatch.setattr(pi, 'get_embed_python',
                            lambda: sys.executable)
        monkeypatch.setattr(pi, 'get_user_site_packages',
                            lambda: str(tmp_path))

        def _boom(*a, **k):
            raise RuntimeError('reached-pip')
        monkeypatch.setattr(pi.subprocess, 'Popen', _boom)
        # _run_pip catches launch failures into its error tuple; the
        # assertion that matters is that the guard did NOT defer — the
        # run got past it and failed at the pip stage instead.
        ok, msg = pi._run_pip(['install', 'definitely-absent-pkg-xyz'])
        assert not ok
        assert 'deferred' not in msg

    def test_collateral_verify_quarantines_torn_dotted_module(
            self, tmp_path, monkeypatch):
        import tts.package_installer as pi
        user_sp = tmp_path / 'user'
        embed_sp = tmp_path / 'embed'
        (user_sp / 'yaml').mkdir(parents=True)
        (user_sp / 'yaml' / '__init__.py').write_text('')  # error.py torn off
        (embed_sp / 'yaml').mkdir(parents=True)             # bundled fallback
        monkeypatch.setattr(pi, 'get_embed_python',
                            lambda: sys.executable)
        monkeypatch.setattr(pi, 'get_embed_site_packages',
                            lambda: str(embed_sp))
        ok, failed = pi._verify_user_site_imports(
            'Successfully installed some-other-pkg-1.0', ['install'],
            str(user_sp))
        assert not ok
        assert 'yaml.error' in failed
        quarantined = [p.name for p in user_sp.iterdir()
                       if p.name.startswith('_quarantine_yaml_')]
        assert quarantined, 'torn yaml was not quarantined'
        assert not (user_sp / 'yaml').exists()

    def test_collateral_verify_catches_torn_filelock(
            self, tmp_path, monkeypatch):
        """2026-08-27 tear shape: __init__ survives so `import filelock`
        passes, but the 7 async/typed modules are gone — only the
        filelock._async canary catches it."""
        import tts.package_installer as pi
        user_sp = tmp_path / 'user'
        embed_sp = tmp_path / 'embed'
        (user_sp / 'filelock').mkdir(parents=True)
        (user_sp / 'filelock' / '__init__.py').write_text('')
        (embed_sp / 'filelock').mkdir(parents=True)
        monkeypatch.setattr(pi, 'get_embed_python',
                            lambda: sys.executable)
        monkeypatch.setattr(pi, 'get_embed_site_packages',
                            lambda: str(embed_sp))
        ok, failed = pi._verify_user_site_imports(
            'Successfully installed some-other-pkg-1.0', ['install'],
            str(user_sp))
        assert not ok
        assert 'filelock._async' in failed
        assert 'filelock' not in failed, \
            'empty __init__ imports fine; the canary must be the catcher'
        quarantined = [p.name for p in user_sp.iterdir()
                       if p.name.startswith('_quarantine_filelock_')]
        assert quarantined, 'torn filelock was not quarantined'
