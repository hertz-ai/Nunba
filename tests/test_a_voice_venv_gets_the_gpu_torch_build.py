"""A voice venv's setup swaps its CPU torch for the build this GPU runs, and a
voice that works keeps working (design_venv_gpu_torch, review findings 1-4, 6).

Measured 2026-12-04: every TTS venv with torch held a CPU build (chatterbox_turbo
2.6.0+cpu, f5_tts 2.15.0+cpu, kokoro 2.14.1+cpu), because install_into_venv
pip-installs from PyPI only.  F5 then raised "Torch not compiled with CUDA
enabled".  Now install_into_venv, after the engine's packages and before its
import check, installs the same torch version's GPU build by its listed wheel
URL, checks torch.cuda.is_available() inside the venv, and on any failure puts
the CPU build of that version back.

Nothing here reaches the network, pip, nvidia-smi or the real venvs under
~/Documents/Nunba/data/venvs: the venv root is this test's tmp folder, and the
index, the GPU reading, the disk reading, pip and the venv's interpreter are
fakes.
"""
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import types
from types import SimpleNamespace

import pytest

from tests.pytorch_index_lines import TORCH_LINES, TORCHAUDIO_LINES, url_of
from tests.test_one_torch_build_choice_for_the_gpu import (
    WHEEL,
    WHEEL_INSTALLED,
    FakeIndex,
    _gpu,
    _write_version,
)
from tts import backend_venv
from tts import package_installer as pi

BACKEND = 'chatterbox_turbo'
PACKAGES = ['chatterbox-tts']

TORCH_CU126 = url_of(TORCH_LINES, 'torch-2.6.0+cu126-cp312-cp312-win_amd64.whl')
TORCH_CPU = url_of(TORCH_LINES, 'torch-2.6.0+cpu-cp312-cp312-win_amd64.whl')
AUDIO_CU126 = url_of(TORCHAUDIO_LINES, 'torchaudio-2.6.0+cu126-cp312-cp312-win_amd64.whl')
AUDIO_CPU = url_of(TORCHAUDIO_LINES, 'torchaudio-2.6.0+cpu-cp312-cp312-win_amd64.whl')
F5_TORCH_CU132 = url_of(TORCH_LINES, 'torch-2.15.0+cu132-cp312-cp312-win_amd64.whl')

# One wheel at its worst moment: the download beside its unpacked files.
ONE_WHEEL_NEED = len(WHEEL) + WHEEL_INSTALLED
PLENTY = 10 ** 12


class Venv:
    """The fakes around one install_into_venv run, and what they saw."""

    def __init__(self, monkeypatch, tmp_path):
        self.pip = []            # every pip command run through Popen
        self.invokes = []        # (module, code) asked of the venv's interpreter
        self.pip_rc = {}         # a URL in the command -> its return code
        self.pip_timeout_on = None
        self.cuda_ok = True
        self.free = {'venv': PLENTY, 'temp': PLENTY}
        self.index = FakeIndex()

        from core.venv_paths import venv_site_packages
        self.site = venv_site_packages(BACKEND)
        os.makedirs(self.site, exist_ok=True)
        pyexe = tmp_path / 'python.exe'
        pyexe.write_text('', encoding='utf-8')
        self.temp_dir = str(tmp_path / 'pip-temp')
        os.makedirs(self.temp_dir, exist_ok=True)

        monkeypatch.setattr(backend_venv, 'ensure_venv', lambda b, *a, **k: pyexe)
        monkeypatch.setattr(backend_venv, '_venv_log_path', lambda b: tmp_path / 'venv.log')
        monkeypatch.setattr(backend_venv, '_kill_proc_tree', lambda proc: None)
        monkeypatch.setattr(backend_venv, 'invoke_in_venv', self._invoke)
        monkeypatch.setattr(backend_venv.subprocess, 'run',
                            lambda cmd, **kw: SimpleNamespace(returncode=0, stdout='', stderr=''))
        monkeypatch.setattr(backend_venv.subprocess, 'Popen', self._popen())
        monkeypatch.setattr(pi, '_http', self.index, raising=False)
        monkeypatch.setattr(pi, '_python_tag', lambda: 'cp312', raising=False)
        monkeypatch.setattr(pi, '_platform_tags', lambda: {'win_amd64'}, raising=False)
        monkeypatch.setattr(tempfile, 'gettempdir', lambda: self.temp_dir)
        import core.platform_paths as pp
        monkeypatch.setattr(pp, 'free_bytes', self._free_bytes)
        _gpu(monkeypatch, driver_cuda='13.1')

    def _free_bytes(self, path):
        p = os.path.abspath(os.fspath(path))
        if p.startswith(os.path.abspath(self.temp_dir)):
            return self.free['temp']
        return self.free['venv']

    def _invoke(self, backend, module, args, timeout=120, _probe_mode=False, code=None):
        self.invokes.append((module, code))
        if code is not None:
            return (0, 'True', '') if self.cuda_ok else (1, '', 'cuda not available')
        return 0, '', ''

    def _popen(self):
        venv = self

        class _Popen:
            def __init__(self, cmd, **kwargs):
                self.args = cmd
                self.pid = 4242
                self.returncode = 0
                venv.pip.append(list(cmd))
                for url, rc in venv.pip_rc.items():
                    if url in cmd:
                        self.returncode = rc
                self._times_out = venv.pip_timeout_on is not None and venv.pip_timeout_on in cmd

            def communicate(self, timeout=None):
                if self._times_out:
                    self._times_out = False
                    raise subprocess.TimeoutExpired(self.args, timeout)
                return '', ''

            def poll(self):
                return self.returncode
        return _Popen

    def forget(self):
        """Start the record afresh for a second install in the same test."""
        self.pip.clear()
        self.invokes.clear()
        self.index.requests.clear()

    def swap_calls(self):
        """The pip commands that install by a listed wheel URL."""
        return [c for c in self.pip if any('.whl' in a for a in c)]


@pytest.fixture
def private_venv_root(monkeypatch, tmp_path):
    """The venv root is this test's folder; the cached root is dropped again
    afterwards so no later test sees it."""
    monkeypatch.setenv('NUNBA_VENV_ROOT_OVERRIDE', str(tmp_path / 'venvs'))
    backend_venv._reset_cache_for_tests()
    yield
    backend_venv._reset_cache_for_tests()


@pytest.fixture
def venv(private_venv_root, monkeypatch, tmp_path):
    return Venv(monkeypatch, tmp_path)


def _swap_lines(caplog):
    return [r for r in caplog.records
            if r.name == 'NunbaBackendVenv' and r.levelno == logging.INFO
            and 'torch' in r.getMessage()]


def test_a_cpu_torch_becomes_the_build_the_driver_runs_with_its_listed_companion(venv, caplog):
    _write_version(venv.site, 'torch', '2.6.0+cpu')
    _write_version(venv.site, 'torchaudio', '2.6.0+cpu')
    caplog.set_level(logging.INFO, logger='NunbaBackendVenv')
    ok, msg = backend_venv.install_into_venv(BACKEND, PACKAGES)
    assert ok, msg
    swaps = venv.swap_calls()
    assert len(swaps) == 1
    cmd = swaps[0]
    for flag in ('--force-reinstall', '--no-deps', '--no-cache-dir'):
        assert flag in cmd
    assert TORCH_CU126 in cmd and AUDIO_CU126 in cmd
    # The swap runs before the import check, and the venv is asked about CUDA.
    module, code = venv.invokes[0]
    assert module == 'torch' and code and 'cuda.is_available' in code
    assert ('chatterbox', None) in venv.invokes[1:]
    assert len(_swap_lines(caplog)) == 1


def test_f5s_torch_takes_the_same_major_newer_minor_build_alone(venv):
    """torch 2.15.0 is listed only as cu132 / cu134 and torchaudio 2.11.1 on
    no CUDA line: torch alone, cu132."""
    _write_version(venv.site, 'torch', '2.15.0+cpu')
    _write_version(venv.site, 'torchaudio', '2.11.1+cpu')
    ok, msg = backend_venv.install_into_venv(BACKEND, PACKAGES)
    assert ok, msg
    (cmd,) = venv.swap_calls()
    assert F5_TORCH_CU132 in cmd
    assert not any('torchaudio' in a for a in cmd)


@pytest.mark.parametrize('short', ['venv', 'temp'])
def test_less_than_twice_the_need_free_means_no_pip_and_one_info_line(venv, caplog, short):
    _write_version(venv.site, 'torch', '2.6.0+cpu')
    _write_version(venv.site, 'torchaudio', '2.6.0+cpu')
    need = 2 * ONE_WHEEL_NEED                  # torch and torchaudio
    venv.free[short] = 2 * need - 1
    caplog.set_level(logging.INFO, logger='NunbaBackendVenv')
    ok, msg = backend_venv.install_into_venv(BACKEND, PACKAGES)
    assert ok, msg
    assert venv.swap_calls() == []
    assert len(_swap_lines(caplog)) == 1


def test_exactly_twice_the_need_free_is_room_enough(venv):
    _write_version(venv.site, 'torch', '2.6.0+cpu')
    _write_version(venv.site, 'torchaudio', '2.6.0+cpu')
    venv.free['venv'] = venv.free['temp'] = 2 * (2 * ONE_WHEEL_NEED)
    ok, msg = backend_venv.install_into_venv(BACKEND, PACKAGES)
    assert ok, msg
    assert len(venv.swap_calls()) == 1


@pytest.mark.parametrize('failure', ['pip-error', 'timeout', 'cuda-check'])
def test_any_failed_swap_puts_the_cpu_build_back_and_the_voice_keeps_working(
        venv, caplog, failure):
    _write_version(venv.site, 'torch', '2.6.0+cpu')
    _write_version(venv.site, 'torchaudio', '2.6.0+cpu')
    if failure == 'pip-error':
        venv.pip_rc[TORCH_CU126] = 1
    elif failure == 'timeout':
        venv.pip_timeout_on = TORCH_CU126
    else:
        venv.cuda_ok = False
    caplog.set_level(logging.INFO, logger='NunbaBackendVenv')
    ok, msg = backend_venv.install_into_venv(BACKEND, PACKAGES)
    assert ok, msg
    swaps = venv.swap_calls()
    assert len(swaps) == 2
    restore = swaps[1]
    assert TORCH_CPU in restore and AUDIO_CPU in restore
    assert '--force-reinstall' in restore and '--no-deps' in restore
    # The import check ran after the restore.
    assert ('chatterbox', None) in venv.invokes
    lines = _swap_lines(caplog)
    assert len(lines) == 1
    text = lines[0].getMessage()
    assert '2.6.0' in text and 'cu126' in text


@pytest.mark.parametrize('case', ['no-gpu', 'already-cuda', 'no-torch'])
def test_no_gpu_or_a_torch_already_on_the_gpu_means_no_extra_pip_call(
        venv, monkeypatch, case):
    """Each case beside its control: the same venv with a CPU torch and a GPU
    does get the one extra pip call, so it is the case that holds it back."""
    _write_version(venv.site, 'torch', '2.6.0+cpu')
    ok, msg = backend_venv.install_into_venv(BACKEND, PACKAGES)
    assert ok, msg
    assert len(venv.swap_calls()) == 1, 'the control: a CPU torch with a GPU is swapped'
    venv.forget()

    if case == 'no-gpu':
        _gpu(monkeypatch, driver_cuda=None, cuda_available=False, name='')
    elif case == 'already-cuda':
        _write_version(venv.site, 'torch', '2.6.0+cu124')
    else:
        shutil.rmtree(os.path.join(venv.site, 'torch'))
    ok, msg = backend_venv.install_into_venv(BACKEND, PACKAGES)
    assert ok, msg
    assert venv.swap_calls() == []
    assert len(venv.pip) == 1                  # the engine's own package
    assert venv.index.requests == []
    assert all(code is None for _m, code in venv.invokes)


# ── the engine's worker lets go of torch before the venv changes (finding 4)

def test_the_engines_worker_is_stopped_before_its_venv_is_installed(
        private_venv_root, monkeypatch, tmp_path):
    events = []

    class Worker:
        python_exe = None

        def stop(self):
            events.append('stop')

    worker = Worker()
    tool = types.ModuleType('fake_voice_tool_for_venv_swap')
    tool.worker = worker
    monkeypatch.setitem(sys.modules, 'fake_voice_tool_for_venv_swap', tool)
    spec = SimpleNamespace(tool_module='fake_voice_tool_for_venv_swap',
                           tool_worker_attr='worker', required_package='chatterbox')
    venv_python = tmp_path / 'Scripts' / 'python.exe'

    def install(engine, packages, *a, **k):
        events.append('install')
        return True, 'installed'

    monkeypatch.setattr(pi, '_hartos_engine_registry', lambda: {BACKEND: spec})
    monkeypatch.setattr(pi, 'BACKEND_VENV_PACKAGES', {BACKEND: PACKAGES})
    monkeypatch.setattr(pi, '_acquire_file_lock', lambda name: True)
    monkeypatch.setattr(pi, '_release_file_lock', lambda name: None)
    monkeypatch.setattr(pi, '_invalidate_import_cache', lambda: None)
    monkeypatch.setattr(pi, '_apply_post_install_patches', lambda b: None)
    monkeypatch.setattr(pi, '_download_model_weights', lambda b, cb=None: (True, 'ok'))
    monkeypatch.setattr(backend_venv, 'ensure_venv', lambda b, *a, **k: venv_python)
    monkeypatch.setattr(backend_venv, 'install_into_venv', install)
    ok, msg = pi.install_backend_full(BACKEND)
    assert ok, msg
    assert events and events[0] == 'stop', events
    assert events.index('stop') < events.index('install')
    assert worker.python_exe == str(venv_python)
