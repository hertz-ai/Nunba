"""A voice venv on an NVIDIA machine gets the CUDA build of its own torch.

RCA 2026-11-30 (installed Nunba, Windows, RTX 2060, driver CUDA 12.9): the
main app had torch 2.6.0+cu124, every engine venv the CPU-only build PyPI
serves on Windows (chatterbox_turbo 2.6.0+cpu, indic_parler 2.15.0+cpu), and
no engine ran on the GPU.  tts.venv_gpu_torch.swap_in_gpu_torch swaps a +cpu
torch for the CUDA build of the same version, and puts the CPU build back
when that cannot be done.

The runner is faked: it answers the commands the module runs.
"""
import subprocess

import pytest

from tts import venv_gpu_torch as vg

SMI = 'NVIDIA-SMI 576.52   Driver Version: 576.52   CUDA Version: 12.9\n'


class FakeRun:
    def __init__(self, versions, smi=SMI, ok_tags=('cu124',), sees_gpu=True):
        self.versions = dict(versions)
        self.smi = smi
        self.ok_tags = set(ok_tags)
        self.sees_gpu = sees_gpu
        self.pips = []

    def __call__(self, cmd, timeout):
        def done(rc, out=''):
            return subprocess.CompletedProcess(cmd, rc, out, '')
        if cmd[0] == 'nvidia-smi':
            return done(0 if self.smi else 1, self.smi or '')
        if cmd[1] == '-c' and 'importlib.metadata' in cmd[2]:
            return done(0, ''.join(f'{k} {v}\n' for k, v in self.versions.items()))
        if cmd[1] == '-c' and 'cuda.is_available' in cmd[2]:
            return done(0 if self.sees_gpu else 3)
        if cmd[1:4] == ['-m', 'pip', 'install']:
            url = cmd[cmd.index('--index-url') + 1]
            tag = url.rsplit('/', 1)[1]
            self.pips.append((tag, [a for a in cmd if '==' in a]))
            if tag == 'cpu' or tag in self.ok_tags:
                return done(0)
            return done(1, 'ERROR: No matching distribution found')
        raise AssertionError(cmd)


@pytest.fixture(autouse=True)
def _not_mac(monkeypatch):
    monkeypatch.setattr(vg.sys, 'platform', 'win32')


def test_driver_cuda_version_is_read_from_nvidia_smi():
    assert vg.driver_cuda_version(FakeRun({})) == (12, 9)
    assert vg.driver_cuda_version(FakeRun({}, smi='')) is None


def test_tags_are_the_ones_the_driver_can_run_newest_first():
    assert vg.cuda_tags_for((12, 9))[:2] == ['cu129', 'cu128']
    assert 'cu130' not in vg.cuda_tags_for((12, 9))
    assert vg.cuda_tags_for((12, 4)) == ['cu124', 'cu121', 'cu118']


def test_cpu_torch_is_swapped_for_the_cuda_build_of_the_same_version():
    run = FakeRun({'torch': '2.6.0+cpu', 'torchaudio': '2.6.0+cpu'})
    assert vg.swap_in_gpu_torch('py', run=run) == 'gpu:cu124'
    # cu129 / cu128 / cu126 have no 2.6.0: tried, refused, then cu124
    assert [t for t, _ in run.pips] == ['cu129', 'cu128', 'cu126', 'cu124']
    assert run.pips[-1][1] == ['torch==2.6.0', 'torchaudio==2.6.0']


def test_no_gpu_no_change():
    run = FakeRun({'torch': '2.6.0+cpu'}, smi='')
    assert vg.swap_in_gpu_torch('py', run=run) == 'no-gpu'
    assert run.pips == []


def test_mac_no_change(monkeypatch):
    monkeypatch.setattr(vg.sys, 'platform', 'darwin')
    run = FakeRun({'torch': '2.6.0'})
    assert vg.swap_in_gpu_torch('py', run=run) == 'no-gpu'
    assert run.pips == []


def test_a_venv_without_torch_or_with_cuda_torch_is_left_alone():
    assert vg.swap_in_gpu_torch('py', run=FakeRun({})) == 'no-torch'
    run = FakeRun({'torch': '2.8.0+cu128'})
    assert vg.swap_in_gpu_torch('py', run=run) == 'already-gpu'
    run = FakeRun({'torch': '2.8.0'})          # Linux PyPI wheels carry CUDA
    assert vg.swap_in_gpu_torch('py', run=run) == 'already-gpu'
    assert run.pips == []


def test_when_no_cuda_build_installs_the_cpu_build_is_put_back():
    run = FakeRun({'torch': '2.6.0+cpu'}, ok_tags=())
    assert vg.swap_in_gpu_torch('py', run=run) == 'cpu-kept'
    assert run.pips[-1] == ('cpu', ['torch==2.6.0+cpu'])


def test_a_cuda_build_that_cannot_see_the_gpu_is_rolled_back():
    run = FakeRun({'torch': '2.6.0+cpu'}, sees_gpu=False)
    assert vg.swap_in_gpu_torch('py', run=run) == 'cpu-kept'
    assert [t for t, _ in run.pips] == ['cu129', 'cu128', 'cu126', 'cu124', 'cpu']
