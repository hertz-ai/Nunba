"""One choice of the torch build this machine's GPU runs (design_venv_gpu_torch,
review findings 2, 5, 7 and 9).

tts.package_installer.gpu_torch_builds answers "which builds of torch==X can
this GPU run, best first".  Its candidates come from PyTorch's own index page
(real lines in tests/pytorch_index_lines.py), never from a list of tags in
code; the driver's CUDA level comes from HARTOS vram_manager.detect_gpu()
('driver_cuda').  The main interpreter's CUDA install and every voice venv's
setup ask it.

Nothing here reaches the network, pip or nvidia-smi: the index, the GPU
reading and pip are fakes.
"""
import io
import os
import sys
import types
import zipfile
from unittest.mock import MagicMock
from urllib.parse import unquote, urlparse

import pytest

from tests.pytorch_index_lines import (
    TORCH_LINES,
    TORCH_PAGE_URL,
    TORCHAUDIO_LINES,
    TORCHAUDIO_PAGE_URL,
    page,
    url_of,
)
from tts import package_installer as pi


def _wheel_zip():
    """A real zip standing in for a wheel: 3000 bytes stored, 5000 deflated."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as zf:
        zf.writestr(zipfile.ZipInfo('torch/a.bin'), b'a' * 3000)
        zf.writestr('torch/b.bin', b'\0' * 5000, compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


WHEEL = _wheel_zip()
WHEEL_INSTALLED = 8000


class FakeIndex:
    """PyTorch's index and wheel server, in memory.  Records every request."""

    def __init__(self, pages=None):
        self.pages = pages if pages is not None else {
            TORCH_PAGE_URL: page(TORCH_LINES),
            TORCHAUDIO_PAGE_URL: page(TORCHAUDIO_LINES),
        }
        self.requests = []

    def __call__(self, url, method='GET', byte_range=None, timeout=60):
        self.requests.append((method, url, byte_range))
        if url in self.pages:
            return {}, self.pages[url].encode('utf-8')
        if '.whl' in url:
            if method == 'HEAD':
                return {'content-length': str(len(WHEEL))}, b''
            assert byte_range is not None, 'a whole wheel was fetched'
            start, end = byte_range
            return {}, WHEEL[start:end + 1]
        raise OSError(f'404 {url}')


def _gpu(monkeypatch, driver_cuda='13.1', cuda_available=True, name='NVIDIA RTX 3070'):
    """HARTOS vram_manager as it answers: detect_gpu() for the GPU, and
    driver_cuda_level() for the driver's CUDA level.  Records how often the
    level was asked."""
    mod = types.ModuleType('integrations.service_tools.vram_manager')
    mod.vram_manager = MagicMock()
    mod.vram_manager.detect_gpu.return_value = {
        'name': name, 'cuda_available': cuda_available,
        'driver_version': '591.44' if cuda_available else None}
    mod.level_asked = []

    def driver_cuda_level():
        mod.level_asked.append(1)
        return driver_cuda
    mod.driver_cuda_level = driver_cuda_level
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.vram_manager', mod)
    return mod


@pytest.fixture
def index(monkeypatch):
    fake = FakeIndex()
    monkeypatch.setattr(pi, '_http', fake, raising=False)
    monkeypatch.setattr(pi, '_python_tag', lambda: 'cp312', raising=False)
    monkeypatch.setattr(pi, '_platform_tags', lambda: {'win_amd64'}, raising=False)
    return fake


def _filename(url):
    return unquote(os.path.basename(urlparse(url).path))


def _cuda(build):
    return int(build[2:-1]), int(build[-1])


# ── the choice: version, Python tag, platform and CUDA order ─────────────

@pytest.mark.parametrize('version, driver, expected_first', [
    ('2.6.0', '13.1', 'cu126'),    # chatterbox_turbo
    ('2.14.1', '13.1', 'cu130'),   # kokoro
    ('2.15.0', '13.1', 'cu132'),   # f5_tts: only newer minors are listed
    ('2.6.0', '12.4', 'cu124'),
    ('2.14.1', '12.4', 'cu126'),   # 12.6 > 12.4, same major: last resort
])
def test_the_chosen_build_is_the_installed_version_for_this_python_and_platform(
        index, monkeypatch, version, driver, expected_first):
    _gpu(monkeypatch, driver_cuda=driver)
    builds = pi.gpu_torch_builds('torch', version)
    assert builds and builds[0][0] == expected_first
    drv = tuple(int(p) for p in driver.split('.'))
    for build, url in builds:
        name = _filename(url)
        assert name.startswith(f'torch-{version}+{build}-'), name
        assert name.endswith('-cp312-cp312-win_amd64.whl'), name
        assert build.startswith('cu')
        assert _cuda(build)[0] <= drv[0], 'a newer CUDA major than the driver is never offered'
        assert url == url_of(TORCH_LINES, name), 'pip gets the listed URL with its #sha256'
    # At or below the driver first, newest first; then the same major's newer
    # minors, nearest first.
    levels = [_cuda(b) for b, _ in builds]
    below = [lv for lv in levels if lv <= drv]
    above = [lv for lv in levels if lv > drv]
    assert levels == below + above
    assert below == sorted(below, reverse=True)
    assert above == sorted(above)


def test_a_version_no_build_of_which_the_driver_runs_gets_none(index, monkeypatch):
    _gpu(monkeypatch, driver_cuda='12.4')
    assert pi.gpu_torch_builds('torch', '2.15.0') == []   # cu132 / cu134 only


def test_no_gpu_gets_no_build_and_reads_no_index(index, monkeypatch):
    _gpu(monkeypatch, driver_cuda=None, cuda_available=False, name='')
    assert pi.gpu_torch_builds('torch', '2.6.0') == []
    assert index.requests == []


def test_a_driver_level_that_is_not_known_keeps_to_cuda_12(index, monkeypatch):
    """cuda_available means the driver runs CUDA 12 (vram_manager's floor);
    with no level read, no CUDA 13 build is offered."""
    _gpu(monkeypatch, driver_cuda=None)
    builds = [b for b, _ in pi.gpu_torch_builds('torch', '2.14.1')]
    assert builds == ['cu126']


def test_the_cpu_build_and_a_companion_are_read_from_the_same_pages(index):
    torch_builds = pi.torch_index_builds('torch', '2.6.0')
    assert set(torch_builds) == {'cpu', 'cu118', 'cu124', 'cu126', 'xpu'}
    assert _filename(torch_builds['cpu']) == 'torch-2.6.0+cpu-cp312-cp312-win_amd64.whl'
    audio = pi.torch_index_builds('torchaudio', '2.6.0')
    assert set(audio) == {'cpu', 'cu124', 'cu126'}
    assert pi.torch_index_builds('torchaudio', '2.11.1') == {}


# ── sizes without downloading ────────────────────────────────────────────

def test_a_wheels_sizes_come_from_one_head_and_its_zip_directory(index):
    url = url_of(TORCH_LINES, 'torch-2.6.0+cu126-cp312-cp312-win_amd64.whl')
    download, installed = pi.wheel_sizes(url)
    assert download == len(WHEEL)
    assert installed == WHEEL_INSTALLED
    heads = [r for r in index.requests if r[0] == 'HEAD']
    gets = [r for r in index.requests if r[0] == 'GET']
    assert len(heads) == 1
    assert gets and all(r[2] is not None for r in gets), 'only ranges are read'
    assert sum(r[2][1] - r[2][0] + 1 for r in gets) < len(WHEEL)


# ── a venv's torch is read from its own folder (finding 9) ───────────────

def _write_version(site, package, version):
    os.makedirs(os.path.join(site, package), exist_ok=True)
    with open(os.path.join(site, package, 'version.py'), 'w', encoding='utf-8') as f:
        f.write("from typing import Optional\n\n"
                "__all__ = ['__version__', 'debug', 'cuda', 'git_version', 'hip']\n"
                f"__version__ = '{version}'\n"
                "debug = False\n")


@pytest.mark.parametrize('version, variant', [
    ('2.6.0+cpu', 'cpu'), ('2.6.0+cu126', 'cu126'), (None, 'none')])
def test_get_torch_variant_reads_a_venvs_folder_and_never_this_process(
        tmp_path, monkeypatch, version, variant):
    site = str(tmp_path / 'Lib' / 'site-packages')
    os.makedirs(site, exist_ok=True)
    if version:
        _write_version(site, 'torch', version)
    fake_torch = types.ModuleType('torch')
    fake_torch.__version__ = '9.9.9+cu999'
    monkeypatch.setitem(sys.modules, 'torch', fake_torch)
    assert pi.get_torch_variant(site) == variant


# ── the main interpreter asks the same function (finding 7) ──────────────

@pytest.fixture
def main_install(monkeypatch, tmp_path, index):
    """_install_gpu_torch_holding_lock with pip, the GPU and python-embed faked.
    pip "fails" so nothing after the install runs; the args are recorded."""
    calls = []

    def fake_run_pip(args, progress_cb=None, timeout=900, stall_timeout=120,
                     heartbeat_s=20):
        calls.append(list(args))
        return False, 'stopped by the test'

    embed = tmp_path / 'python-embed' / 'Lib' / 'site-packages'
    embed.mkdir(parents=True)
    _gpu(monkeypatch, driver_cuda='13.1')
    monkeypatch.setattr(pi, '_run_pip', fake_run_pip)
    monkeypatch.setattr(pi, 'get_torch_variant', lambda *a, **k: 'cpu')
    monkeypatch.setattr(pi, 'get_embed_site_packages', lambda: str(embed))
    return calls, embed


def _index_url(args):
    return args[args.index('--index-url') + 1]


def test_the_main_install_takes_its_build_from_the_shared_function(main_install, monkeypatch):
    calls, embed = main_install
    _write_version(str(embed), 'torch', '2.14.1+cpu')
    asked = []

    def shared(package, version=None, python_tag=None, listed=None):
        asked.append((package, version))
        return [('cu999', 'https://example.invalid/torch.whl')]

    monkeypatch.setattr(pi, 'gpu_torch_builds', shared, raising=False)
    pi._install_gpu_torch_holding_lock(None)
    assert asked == [('torch', '2.14.1')]
    assert _index_url(calls[0]) == 'https://download.pytorch.org/whl/cu999'
    assert 'torch==2.14.1' in calls[0]


def test_the_drivers_cuda_level_is_asked_only_when_a_build_is_chosen(
        main_install, monkeypatch):
    """The boot reaches the main install on every start.  With torch already
    on the GPU it returns before any build is chosen, so the extra nvidia-smi
    run behind driver_cuda_level() is never made there."""
    _calls, embed = main_install
    vm = sys.modules['integrations.service_tools.vram_manager']
    _write_version(str(embed), 'torch', '2.14.1+cpu')
    pi._install_gpu_torch_holding_lock(None)
    assert len(vm.level_asked) == 1, 'the control: choosing a build asks once'
    vm.level_asked.clear()
    monkeypatch.setattr(pi, 'get_torch_variant', lambda *a, **k: 'cu124')
    ok, _msg = pi._install_gpu_torch_holding_lock(None)
    assert ok
    assert vm.level_asked == []


def test_the_bundled_version_comes_from_python_embeds_version_py(main_install):
    calls, embed = main_install
    _write_version(str(embed), 'torch', '2.14.1+cpu')
    pi._install_gpu_torch_holding_lock(None)
    assert 'torch==2.14.1' in calls[0]
    assert _index_url(calls[0]) == 'https://download.pytorch.org/whl/cu130'


def test_an_installed_app_with_only_torchs_dist_info_still_gets_its_version(main_install):
    """The installed python-embed keeps torch-2.10.0+cpu.dist-info and no
    torch/ folder once an earlier CUDA install removed it."""
    calls, embed = main_install
    (embed / 'torch-2.6.0+cpu.dist-info').mkdir()
    (embed / 'torch-2.6.0+cpu.dist-info' / 'METADATA').write_text(
        'Metadata-Version: 2.1\nName: torch\nVersion: 2.6.0+cpu\n', encoding='utf-8')
    pi._install_gpu_torch_holding_lock(None)
    assert 'torch==2.6.0' in calls[0]
    assert _index_url(calls[0]) == 'https://download.pytorch.org/whl/cu126'


def test_an_unknown_bundled_version_still_installs_the_newest_build_the_driver_runs(
        main_install):
    """Never declines for an unknown version: today's behaviour, the newest
    build on the index the driver runs, unpinned."""
    calls, _embed = main_install
    pi._install_gpu_torch_holding_lock(None)
    assert calls, 'the install must still run'
    assert 'torch' in calls[0] and not any(a.startswith('torch==') for a in calls[0])
    assert _index_url(calls[0]) == 'https://download.pytorch.org/whl/cu130'
