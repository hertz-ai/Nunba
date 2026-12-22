"""Kokoro speaks through audio.cpp's server once Nunba's auto setup has fetched
it, the way llama.cpp is set up (owner 2026-12-11: "let's quickly wire it
similar to how llama.cpp is autosetup").

English went to Piper: the Python Kokoro runs on its venv's CPU torch build,
which the ladder puts after Piper, and it was demoted until 13 Dec after four
failures with nothing checking it again.  tts/audio_cpp.py fetches the server
through LlamaInstaller's own steps (the release asset, download, extract) and
the GGUF through HARTOS model_storage into the voice's own model folder (as
DviTTS's model is fetched), and points the HARTOS kokoro worker at them; the
voice stays the one 'kokoro' backend, with its venv as the fallback.

What is pinned here:
  * the release asset is picked as llama.cpp's is (owner 2026-12-14 approved
    the GPU builds: "not bespoke, shd work in a brand new installation of
    nunba in different machine"): NVIDIA the lowest CUDA build its card needs
    and its driver runs, with that build's cudart, else Vulkan; AMD/Intel
    Vulkan; Linux Vulkan, never the Colab CUDA build; Apple silicon Metal, an
    Intel Mac the CPU build; no GPU the CPU build; a build the install drive
    cannot hold gives way to the next;
  * what was installed is recorded beside it and named to the worker
    (AUDIOCPP_BACKEND); a CPU install on a machine with a GPU fetches the GPU
    build, into a staging folder swapped in only when whole; a failed fetch is
    tried again at the next start, and a machine with no GPU build to take is
    not looked at again until its GPU facts change;
  * what is set up is found (server, GGUF, eSpeak-ng from the voice's venv),
    and the worker is pointed at it once, a running one stopped to take it,
    at the app's start (package_installer's worker wiring) and after a fetch;
  * install fetches what is missing and nothing without the venv's eSpeak-ng;
  * at the start of the engine that speaks, a voice not set up is fetched and
    gets the one check an install gets: a real synthesis when it is not
    demoted, the repaired-voice check when it is (tests/
    test_a_repaired_voice_comes_back.py pins that check for audio.cpp); a
    voice already set up gets nothing here.

No network, no process: the release list, the downloads and the synthesis are
the test's.  The folders are real, under the test's tmp folder.
"""
import io
import json
import os
import sys
import threading
import time
import types
import zipfile

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import tts.tts_engine as te  # noqa: E402
from llama.llama_installer import LlamaInstaller  # noqa: E402
from tts import audio_cpp  # noqa: E402
from tts.tts_engine import BACKEND_KOKORO, TTSEngine  # noqa: E402

# conftest's _no_real_audio_cpp_set_up stands these in for every test; the
# tests here that need the real ones put them back.
_REAL_INSTALL = audio_cpp.install
_REAL_SET_UP = TTSEngine._set_up_audio_cpp_voices

# audio.cpp v0.9.8's Windows assets, as its GitHub release lists them.
V098 = 'v0.9.8'
V098_WINDOWS = [
    'audio-v0.9.8-bin-windows-x64-cpu-portable.zip', 'audio-v0.9.8-bin-windows-x64-cpu.zip',
    'audio-v0.9.8-bin-windows-x64-cuda12.4.zip', 'audio-v0.9.8-bin-windows-x64-cuda13.3.zip',
    'audio-v0.9.8-bin-windows-x64-vulkan-portable.zip', 'audio-v0.9.8-bin-windows-x64-vulkan.zip',
    'audio-v0.9.8-cudart-windows-x64-cuda12.4.zip', 'audio-v0.9.8-lib-windows-x64-cpu.zip',
    'audio-v0.9.8-bin-ubuntu-x64-cpu.tar.gz', 'audio-v0.9.8-bin-macos-arm64-metal.tar.gz',
]
GGUF_REPO = 'audio-cpp/audio.cpp-gguf'
GGUF_FILE = 'Kokoro-82M-GGUF/kokoro-82m-q8_0.gguf'


@pytest.fixture(autouse=True)
def _nothing_found_yet(monkeypatch, tmp_path):
    """Nothing found before the test, and audio.cpp's folder is this test's
    own (the run's private home is shared by every test in it).  The machine
    has no GPU unless a test says so: no test asks the real nvidia-smi."""
    monkeypatch.setattr(audio_cpp, '_FOUND', {})
    monkeypatch.setattr(audio_cpp, 'home_dir', lambda: tmp_path / 'home')
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'gpu_facts',
                        lambda self: ('none', None, None), raising=False)


def _installer(os_name='windows', gpu='cuda'):
    inst = audio_cpp.AudioCppInstaller()
    inst.os_name = os_name
    inst._gpu = gpu
    return inst


# ── The release asset ─────────────────────────────────────────────────
# Owner 2026-12-14: the GPU builds are approved, "not bespoke, shd work in a
# brand new installation of nunba in different machine".  The pick is
# LlamaInstaller's policy for audio.cpp's names: NVIDIA takes the lowest CUDA
# build its card needs and its driver runs (with that build's cudart), else
# Vulkan; AMD/Intel take Vulkan; Linux takes Vulkan (never the Colab CUDA
# build); Apple silicon takes Metal and an Intel Mac the CPU build; no GPU,
# the CPU build.  A build the install drive cannot hold (its archives, kept
# while they unpack to about twice their size) gives way to the next one.

MB = 1024 * 1024
# The other platforms' assets and the archives' sizes, as v0.9.8 lists them.
V098_OTHERS = [
    'audio-v0.9.8-cudart-windows-x64-cuda13.3.zip',
    'audio-v0.9.8-bin-ubuntu-x64-vulkan.tar.gz', 'audio-v0.9.8-bin-ubuntu-x64-cuda12.8-colab.tar.gz',
    'audio-v0.9.8-bin-macos-x64-cpu.tar.gz',
]
SIZES = {
    'audio-v0.9.8-bin-windows-x64-cpu.zip': 37 * MB,
    'audio-v0.9.8-bin-windows-x64-vulkan.zip': 87 * MB,
    'audio-v0.9.8-bin-windows-x64-cuda12.4.zip': 454 * MB,
    'audio-v0.9.8-bin-windows-x64-cuda13.3.zip': 274 * MB,
    'audio-v0.9.8-cudart-windows-x64-cuda12.4.zip': 579 * MB,
    'audio-v0.9.8-cudart-windows-x64-cuda13.3.zip': 548 * MB,
}


def _assets(names=None):
    names = V098_WINDOWS + V098_OTHERS if names is None else names
    return {n: {'size': SIZES.get(n, 40 * MB)} for n in names}


def _card(inst, cc=(8, 6), driver_cuda=(13, 0), free_gb=100.0):
    """The NVIDIA facts the pick reads: the card's compute capability, the
    newest CUDA its driver runs (nvidia-smi's "CUDA Version"), and the free
    space on the drive audio.cpp installs to."""
    inst._cuda_compute_capability = lambda: cc
    inst._driver_cuda_version = lambda: driver_cuda
    inst._free_bytes = lambda: int(free_gb * 1024 ** 3)
    return inst


CUDA124 = ['audio-v0.9.8-bin-windows-x64-cuda12.4.zip', 'audio-v0.9.8-cudart-windows-x64-cuda12.4.zip']
CUDA133 = ['audio-v0.9.8-bin-windows-x64-cuda13.3.zip', 'audio-v0.9.8-cudart-windows-x64-cuda13.3.zip']
VULKAN = ['audio-v0.9.8-bin-windows-x64-vulkan.zip']
CPU = ['audio-v0.9.8-bin-windows-x64-cpu.zip']


def test_nvidia_gets_the_lowest_cuda_build_its_card_and_driver_take_with_its_cudart():
    """An RTX 3070 (compute capability 8.6) under a driver that runs CUDA 13:
    the lowest CUDA build, 12.4, as llama.cpp's pick, with its cudart."""
    inst = _card(_installer('windows', 'cuda'), cc=(8, 6), driver_cuda=(13, 0))
    assert inst._select_release_assets(_assets(), V098) == (CUDA124, 'cuda')


def test_a_card_that_needs_a_newer_cuda_gets_the_build_that_has_it():
    """An RTX 50 card (compute capability 12.0) needs CUDA 12.8 or newer, so
    12.4 cannot run it: it gets 13.3, which its driver (CUDA 13.4) runs."""
    inst = _card(_installer('windows', 'cuda'), cc=(12, 0), driver_cuda=(13, 4))
    assert inst._select_release_assets(_assets(), V098) == (CUDA133, 'cuda')


def test_a_driver_too_old_for_every_cuda_build_gets_vulkan():
    inst = _card(_installer('windows', 'cuda'), cc=(8, 6), driver_cuda=(12, 2))
    assert inst._select_release_assets(_assets(), V098) == (VULKAN, 'vulkan')


def test_a_cuda_build_without_its_cudart_is_not_picked():
    names = [n for n in V098_WINDOWS + V098_OTHERS if 'cudart' not in n]
    inst = _card(_installer('windows', 'cuda'))
    assert inst._select_release_assets(_assets(names), V098) == (VULKAN, 'vulkan')


def test_too_little_disk_for_the_cuda_pair_takes_vulkan():
    """The 12.4 pair is 1 GB of archives that unpack to 2 GB; 2 GB free on
    the install drive holds the 87 MB Vulkan build, not the pair."""
    inst = _card(_installer('windows', 'cuda'), free_gb=2.0)
    assert inst._select_release_assets(_assets(), V098) == (VULKAN, 'vulkan')


def test_too_little_disk_for_any_gpu_build_keeps_the_cpu_build():
    inst = _card(_installer('windows', 'cuda'), free_gb=0.2)
    assert inst._select_release_assets(_assets(), V098) == (CPU, 'cpu')


@pytest.mark.parametrize('gpu, expected', [('vulkan', (VULKAN, 'vulkan')),
                                           ('none', (CPU, 'cpu')),
                                           ('cpu', (CPU, 'cpu'))])
def test_amd_or_intel_gets_vulkan_and_no_gpu_gets_the_cpu_build(gpu, expected):
    inst = _card(_installer('windows', gpu))
    assert inst._select_release_assets(_assets(), V098) == expected


@pytest.mark.parametrize('gpu', ['cuda', 'vulkan'])
def test_linux_gets_vulkan_for_any_gpu_and_never_the_colab_cuda_build(gpu):
    inst = _card(_installer('linux', gpu))
    assert inst._select_release_assets(_assets(), V098) == (
        ['audio-v0.9.8-bin-ubuntu-x64-vulkan.tar.gz'], 'vulkan')


def test_linux_without_a_gpu_gets_the_cpu_build():
    inst = _card(_installer('linux', 'none'))
    assert inst._select_release_assets(_assets(), V098) == (
        ['audio-v0.9.8-bin-ubuntu-x64-cpu.tar.gz'], 'cpu')


@pytest.mark.parametrize('machine, expected', [
    ('arm64', (['audio-v0.9.8-bin-macos-arm64-metal.tar.gz'], 'metal')),
    ('x86_64', (['audio-v0.9.8-bin-macos-x64-cpu.tar.gz'], 'cpu'))])
def test_apple_silicon_gets_metal_and_an_intel_mac_the_cpu_build(machine, expected, monkeypatch):
    """Not llama.cpp's x64-to-arm64 fallback: Rosetta 2 runs x64 code on an
    arm64 Mac, never arm64 code on an Intel one."""
    import platform
    monkeypatch.setattr(platform, 'machine', lambda: machine)
    inst = _card(_installer('darwin', 'metal'))
    assert inst._select_release_assets(_assets(), V098) == expected


def test_a_release_without_the_cpu_build_gives_none():
    names = [n for n in V098_WINDOWS if not n.endswith('-x64-cpu.zip')]
    inst = _card(_installer('windows', 'none'))
    assert inst._select_release_assets(_assets(names), V098) == ([], 'cpu')


def test_the_download_reads_audio_cpps_releases_and_installs_beside_llama_cpp(monkeypatch):
    """try_download_prebuilt, LlamaInstaller's own, reads 0xShug0/audio.cpp's
    releases and extracts the server where find_server looks; llama.cpp's
    installer still reads ggml-org's."""
    asked = []
    release = [{'tag_name': V098, 'assets': [
        {'name': n, 'browser_download_url': f'https://example.invalid/{n}'}
        for n in V098_WINDOWS]}]

    def urlopen(req, timeout=None):
        asked.append(req.full_url)
        return io.BytesIO(json.dumps(release).encode())

    def download(self, url, dest, progress_callback=None):
        asked.append(url)
        with zipfile.ZipFile(dest, 'w') as z:   # the release zip is flat
            z.writestr('audiocpp_server.exe', b'MZ')
            z.writestr('model_specs/kokoro_tts.json', b'{}')
            z.writestr('tools/model_manager_v2.py', b'')

    import urllib.request
    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(LlamaInstaller, 'download_file_with_progress', download)
    # A machine with no GPU: this test pins where the download lands, not the
    # pick (the pick's own tests are above).
    inst = _installer('windows', 'none')
    assert inst.find_server() is None
    assert inst.try_download_prebuilt()
    assert asked == ['https://api.github.com/repos/0xShug0/audio.cpp/releases?per_page=20',
                     'https://example.invalid/audio-v0.9.8-bin-windows-x64-cpu.zip']
    bin_dir = inst.install_dir / 'build' / 'bin' / 'Release'
    assert inst.find_server() == str(bin_dir / 'audiocpp_server.exe')
    # A flat archive keeps its folders: only one top folder every file shares
    # is stripped.
    assert (bin_dir / 'model_specs' / 'kokoro_tts.json').is_file()
    assert (bin_dir / 'tools' / 'model_manager_v2.py').is_file()
    assert inst.install_dir == audio_cpp.home_dir() / '.nunba' / 'audio.cpp'
    assert LlamaInstaller().install_dir.parts[-2:] == ('.nunba', 'llama.cpp')
    assert LlamaInstaller.RELEASES_REPO == 'ggml-org/llama.cpp'


@pytest.mark.parametrize('platform, library', [
    ('win32', 'espeak-ng.dll'), ('darwin', 'libespeak-ng.dylib'), ('linux', 'libespeak-ng.so')])
def test_each_os_names_its_own_espeak_library(monkeypatch, platform, library):
    monkeypatch.setattr(audio_cpp, 'sys', types.SimpleNamespace(platform=platform))
    assert audio_cpp.espeak_library_name() == library


@pytest.mark.parametrize('os_name, exe', [
    ('windows', 'audiocpp_server.exe'), ('linux', 'audiocpp_server'), ('darwin', 'audiocpp_server')])
def test_each_os_names_its_own_server(os_name, exe):
    inst = _installer(os_name)
    assert inst.server_path() == inst.install_dir / 'build' / 'bin' / 'Release' / exe


# ── What is set up, and the worker pointed at it ─────────────────────

@pytest.fixture
def storage(tmp_path, monkeypatch):
    """HARTOS model_storage, its folder this test's own and its download the
    test's: it lays the files asked for and records the receipt."""
    from integrations.service_tools.model_storage import model_storage
    root = tmp_path / 'engines'
    done = set()
    fetched = []

    def download(name, repo, **kwargs):
        patterns = tuple(kwargs.get('allow_patterns') or ())
        fetched.append((name, repo, list(patterns)))
        for p in patterns:
            f = root / name / p
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b'GGUF')
        done.add((name, patterns))
        return root / name

    monkeypatch.setattr(model_storage, 'get_tool_dir', lambda name: root / name)
    monkeypatch.setattr(model_storage, 'hf_download_is_complete',
                        lambda name, allow_patterns=None:
                        (name, tuple(allow_patterns or ())) in done)
    monkeypatch.setattr(model_storage, 'download_hf_model', download)
    return types.SimpleNamespace(root=root, fetched=fetched, download=download)


@pytest.fixture
def box(tmp_path, monkeypatch, storage):
    """A machine where audio.cpp can be set up: the voice's venv holds the
    espeakng_loader eSpeak-ng, the server is where try_download_prebuilt puts
    it, and the GGUF is where model_storage fetched it.  The library and the
    server have this OS's file names, as audio_cpp looks for them (Windows
    names alone left the box empty on Linux and macOS: CI run on #109,
    14 Dec)."""
    import core.venv_paths as venv_paths
    venvs = tmp_path / 'venvs'
    monkeypatch.setattr(venv_paths, 'venv_site_packages',
                        lambda b: str(venvs / b / 'Lib' / 'site-packages'))

    def lay(espeak=True, server=True, model=True):
        if espeak:
            loader = venvs / 'kokoro' / 'Lib' / 'site-packages' / 'espeakng_loader'
            (loader / 'espeak-ng-data').mkdir(parents=True, exist_ok=True)
            (loader / audio_cpp.espeak_library_name()).write_bytes(b'MZ')
            (loader / 'espeak-ng-data' / 'phontab').write_bytes(b'x')
        if server:
            exe = audio_cpp.AudioCppInstaller().server_path()
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.write_bytes(b'MZ')
        if model:
            storage.download('kokoro', GGUF_REPO, allow_patterns=[GGUF_FILE])
            storage.fetched.clear()
    return types.SimpleNamespace(lay=lay, gguf=storage.root / 'kokoro' / GGUF_FILE,
                                 venvs=venvs, storage=storage)


@pytest.mark.parametrize('missing', ['espeak', 'server', 'model'])
def test_nothing_is_found_while_a_part_is_missing(box, missing):
    box.lay(**{missing: False})
    assert audio_cpp.runtime(BACKEND_KOKORO) is None
    assert audio_cpp.installed_stamp(BACKEND_KOKORO) == ''


def test_a_gguf_whose_download_is_not_whole_is_not_found(box):
    """The file is there but model_storage has no whole receipt for it (a
    download cut short): not set up."""
    box.lay(model=False)
    box.gguf.parent.mkdir(parents=True, exist_ok=True)
    box.gguf.write_bytes(b'GG')
    assert audio_cpp.runtime(BACKEND_KOKORO) is None


def test_a_voice_with_no_gguf_has_no_audio_cpp(box):
    box.lay()
    assert audio_cpp.runtime('piper') is None
    assert not audio_cpp.can_set_up('piper')


def test_what_is_set_up_is_found_with_the_venvs_espeak(box):
    box.lay()
    env = audio_cpp.runtime(BACKEND_KOKORO)
    loader = box.venvs / 'kokoro' / 'Lib' / 'site-packages' / 'espeakng_loader'
    assert env == {
        'AUDIOCPP_SERVER': audio_cpp.AudioCppInstaller().find_server(),
        'AUDIOCPP_MODEL': str(box.gguf),
        'AUDIOCPP_ESPEAK_LIBRARY': str(loader / audio_cpp.espeak_library_name()),
        'AUDIOCPP_ESPEAK_DATA': str(loader / 'espeak-ng-data'),
        # An install with no record is the CPU build every install was
        # before the GPU builds were approved (owner 14 Dec).
        'AUDIOCPP_BACKEND': 'cpu',
    }
    assert audio_cpp.installed_stamp(BACKEND_KOKORO)


@pytest.fixture
def worker(monkeypatch):
    """The HARTOS kokoro worker, its environment its own for this test and
    its stop counted (no process runs)."""
    from integrations.service_tools import kokoro_tool
    stops = []
    monkeypatch.setattr(kokoro_tool._tool, 'env', {})
    monkeypatch.setattr(kokoro_tool._tool, 'stop', lambda: stops.append(1))
    return types.SimpleNamespace(tool=kokoro_tool._tool, stops=stops)


def test_the_worker_is_pointed_at_it_once(box, worker):
    box.lay()
    assert audio_cpp.wire_worker(BACKEND_KOKORO)
    assert worker.tool.env == audio_cpp.runtime(BACKEND_KOKORO)
    assert worker.stops == [1]   # a worker running without it starts again with it
    assert audio_cpp.wire_worker(BACKEND_KOKORO)
    assert worker.stops == [1]


def test_nothing_set_up_leaves_the_worker_alone(box, worker):
    box.lay(server=False)
    assert not audio_cpp.wire_worker(BACKEND_KOKORO)
    assert worker.tool.env == {} and worker.stops == []


def test_the_apps_start_points_the_worker_at_it(box, worker, monkeypatch):
    """package_installer's worker wiring at the app's start, beside a venv's
    python: no runnable check has to do it."""
    box.lay()
    from tts import backend_venv, package_installer
    monkeypatch.setattr(backend_venv, 'is_venv_healthy', lambda b, probe_module=None: False)
    package_installer._wire_existing_venv_workers()
    assert worker.tool.env == audio_cpp.runtime(BACKEND_KOKORO)


@pytest.fixture
def real_install(monkeypatch):
    monkeypatch.setattr(audio_cpp, 'install', _REAL_INSTALL)


def test_install_fetches_nothing_without_the_venvs_espeak(box, real_install, monkeypatch):
    box.lay(espeak=False, server=False, model=False)
    fetched = []
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'try_download_prebuilt',
                        lambda self: fetched.append('server') or True)
    assert not audio_cpp.install(BACKEND_KOKORO)
    assert fetched == [] and box.storage.fetched == []


def test_install_fetches_the_server_and_the_gguf_then_points_the_worker(
        box, worker, real_install, monkeypatch):
    box.lay(server=False, model=False)
    fetched = []

    def server(self):   # lays the server where it was asked to, as the real fetch does
        fetched.append('server')
        exe = self.server_path()
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b'MZ')
        return True

    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'try_download_prebuilt', server)
    assert audio_cpp.install(BACKEND_KOKORO)
    assert fetched == ['server']
    assert box.storage.fetched == [('kokoro', GGUF_REPO, [GGUF_FILE])]
    assert worker.tool.env['AUDIOCPP_MODEL'] == str(box.gguf)


def test_install_fetches_only_what_is_missing(box, worker, real_install, monkeypatch):
    box.lay(model=False)
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'try_download_prebuilt',
                        lambda self: pytest.fail('the server is there'))
    assert audio_cpp.install(BACKEND_KOKORO)
    assert box.storage.fetched == [('kokoro', GGUF_REPO, [GGUF_FILE])]
    box.storage.fetched.clear()
    assert audio_cpp.install(BACKEND_KOKORO)
    assert box.storage.fetched == []


# ── What was installed, and a CPU install moving to the GPU build ─────
# Owner 2026-12-14.  The install writes what it picked into the audio.cpp
# folder (never read back from the files: the Vulkan build is one static exe,
# like the CPU one).  A CPU install on a machine with a GPU fetches the GPU
# build into a staging folder and swaps it in only when it is whole; a fetch
# that fails is tried again at the next start, and a machine with no GPU build
# to take is not looked at again until its GPU facts change.

def _record(accel, **extra):
    folder = _installer().install_dir
    folder.mkdir(parents=True, exist_ok=True)
    (folder / audio_cpp.INSTALL_RECORD).write_text(json.dumps(dict(accel=accel, **extra)))


@pytest.fixture
def gpu_box(box, monkeypatch):
    """An RTX 3070 (compute capability 8.6) whose driver runs CUDA 13.0."""
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'gpu_facts',
                        lambda self: ('cuda', (8, 6), (13, 0)), raising=False)
    return box


def _fetch(monkeypatch, ok=True, seen=None):
    """try_download_prebuilt lays the CUDA server where it was asked to (the
    staging folder, for an upgrade) and says what it picked."""
    def fetch(self):
        if seen is not None:
            seen.append(self.install_dir)
        if not ok:
            return False
        exe = self.server_path()
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b'MZ-cuda')
        self.picked = (V098, 'cuda')
        return True
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'try_download_prebuilt', fetch)


def _server_bytes():
    from pathlib import Path
    return Path(audio_cpp.AudioCppInstaller().find_server()).read_bytes()


def test_runtime_names_the_installed_backend_and_still_caches(box, monkeypatch):
    box.lay()
    _record('cuda')
    looks = []
    real = audio_cpp.AudioCppInstaller.find_server
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'find_server',
                        lambda self: looks.append(1) or real(self))
    assert audio_cpp.runtime(BACKEND_KOKORO)['AUDIOCPP_BACKEND'] == 'cuda'
    assert audio_cpp.runtime(BACKEND_KOKORO)['AUDIOCPP_BACKEND'] == 'cuda'
    assert looks == [1]   # the second answer is the cached one


def test_a_fresh_install_records_the_build_it_picked(gpu_box, worker, real_install, monkeypatch):
    gpu_box.lay(server=False)
    _fetch(monkeypatch)
    assert audio_cpp.install(BACKEND_KOKORO)
    assert audio_cpp.runtime(BACKEND_KOKORO)['AUDIOCPP_BACKEND'] == 'cuda'
    assert worker.tool.env['AUDIOCPP_BACKEND'] == 'cuda'


def test_a_cpu_install_on_a_gpu_machine_is_upgraded_once(gpu_box, worker, real_install, monkeypatch):
    gpu_box.lay()   # this desktop: the CPU build of 13 Dec, no record
    seen = []
    _fetch(monkeypatch, seen=seen)
    assert audio_cpp.install(BACKEND_KOKORO)
    assert _server_bytes() == b'MZ-cuda'
    assert len(seen) == 1 and seen[0] != _installer().install_dir   # fetched beside, swapped in
    assert audio_cpp.runtime(BACKEND_KOKORO)['AUDIOCPP_BACKEND'] == 'cuda'
    assert worker.tool.env['AUDIOCPP_BACKEND'] == 'cuda'
    assert audio_cpp.install(BACKEND_KOKORO)
    assert len(seen) == 1   # once


def test_a_failed_gpu_fetch_is_tried_again_at_the_next_start(
        gpu_box, worker, real_install, monkeypatch):
    """rv_2848 F5: one network drop kept the CPU build until the next driver
    update.  As llama.cpp's CPU-to-GPU upgrade: tried again next time, while
    the CPU server speaks."""
    gpu_box.lay()
    seen = []
    _fetch(monkeypatch, ok=False, seen=seen)
    assert audio_cpp.install(BACKEND_KOKORO)   # the CPU server still speaks
    assert audio_cpp.runtime(BACKEND_KOKORO)['AUDIOCPP_BACKEND'] == 'cpu'
    assert audio_cpp.install(BACKEND_KOKORO)
    assert len(seen) == 2
    _fetch(monkeypatch, seen=seen)               # the network is back
    assert audio_cpp.install(BACKEND_KOKORO)
    assert _server_bytes() == b'MZ-cuda'


def test_a_machine_with_no_gpu_build_to_take_is_not_looked_at_again_until_its_gpu_changes(
        gpu_box, worker, real_install, monkeypatch):
    """The pick itself says no GPU build fits (card, driver or disk): that
    answer holds until the machine's GPU facts change."""
    gpu_box.lay()
    seen = []

    def cpu_only(self):
        seen.append(self.install_dir)
        self.picked = (V098, 'cpu')
        return False
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'try_download_prebuilt', cpu_only)
    assert audio_cpp.install(BACKEND_KOKORO)
    assert audio_cpp.install(BACKEND_KOKORO)
    assert len(seen) == 1 and _server_bytes() == b'MZ'
    # A new driver is a new answer to "which build can run here".
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'gpu_facts',
                        lambda self: ('cuda', (8, 6), (13, 1)), raising=False)
    audio_cpp.install(BACKEND_KOKORO)
    assert len(seen) == 2


def test_the_drivers_cuda_is_read_from_hartos_not_from_another_nvidia_smi_run(monkeypatch):
    """rv_2848 F1: vram_manager.driver_cuda_level reads it once per driver."""
    import importlib
    vm_mod = importlib.import_module('integrations.service_tools.vram_manager')   # the module, not the package's instance
    inst = audio_cpp.AudioCppInstaller()
    monkeypatch.setattr(inst, '_nvidia_smi', lambda *a: pytest.fail('nvidia-smi run again'))
    monkeypatch.setattr(vm_mod, 'driver_cuda_level', lambda: '13.1')
    assert inst._driver_cuda_version() == (13, 1)
    monkeypatch.setattr(vm_mod, 'driver_cuda_level', lambda: None)
    assert inst._driver_cuda_version() is None


def test_free_disk_is_core_platform_paths_reading(monkeypatch):
    """rv_2848 F2: the one free-disk reading at a path."""
    import core.platform_paths as pp
    inst = audio_cpp.AudioCppInstaller()
    asked = []
    monkeypatch.setattr(pp, 'free_bytes', lambda path: asked.append(str(path)) or 123)
    assert inst._free_bytes() == 123 and asked == [str(inst.install_dir)]

    def gone(path):
        raise OSError('no drive')
    monkeypatch.setattr(pp, 'free_bytes', gone)
    assert inst._free_bytes() is None


def test_an_upgrade_that_fails_midway_keeps_the_working_server(gpu_box, worker, real_install, monkeypatch):
    gpu_box.lay()

    def half(self):   # the server archive unpacked, its cudart did not
        exe = self.server_path()
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b'MZ-cuda')
        return False

    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'try_download_prebuilt', half)
    assert audio_cpp.install(BACKEND_KOKORO)
    assert _server_bytes() == b'MZ'
    assert audio_cpp.runtime(BACKEND_KOKORO)['AUDIOCPP_BACKEND'] == 'cpu'


def test_a_machine_without_a_gpu_never_looks_for_a_gpu_build(box, worker, real_install, monkeypatch):
    box.lay()
    monkeypatch.setattr(audio_cpp.AudioCppInstaller, 'try_download_prebuilt',
                        lambda self: pytest.fail('no GPU: nothing to fetch'))
    assert audio_cpp.install(BACKEND_KOKORO)
    assert audio_cpp.runtime(BACKEND_KOKORO)['AUDIOCPP_BACKEND'] == 'cpu'


# ── At the start of the engine that speaks ────────────────────────────

@pytest.fixture
def start(tmp_path, monkeypatch):
    """Starting the app: the one engine that speaks, as get_tts_engine makes
    it, with kokoro demoted on file (four failures, until 13 Dec) when asked;
    returns the engine once its audio.cpp set-up has finished.  The check and
    the repaired-voice check are counted, not run."""
    state = tmp_path / 'tts_state.json'
    monkeypatch.setattr(te, '_get_tts_state_path', lambda: str(state))
    monkeypatch.setattr(TTSEngine, '_set_up_audio_cpp_voices', _REAL_SET_UP)
    run = types.SimpleNamespace(state=state, checks=[], rechecks=[], installs=[])
    monkeypatch.setattr(TTSEngine, '_recheck_repaired_voices',
                        lambda self: run.rechecks.append(1))
    monkeypatch.setattr(TTSEngine, '_check_and_heal',
                        lambda self, backend, progress=None:
                        run.checks.append(backend) or types.SimpleNamespace(ok=True))

    def go(demoted=False):
        if demoted:
            now = time.time()
            state.write_text(json.dumps({
                'schema': te._TTS_STATE_SCHEMA, 'updated_at': now,
                'demoted': {BACKEND_KOKORO: {'first_demoted_at': now - 60,
                                             'expires_at': now + 2 * 86400,
                                             'failures_at_demotion': 4}},
                'spoken_languages': [], 'voice_record': {}}), encoding='utf-8')
        monkeypatch.setattr(te, '_engine', None)
        engine = te.get_tts_engine(auto_init=False)
        for thread in threading.enumerate():
            if thread.name == 'tts-audio-cpp-setup':
                thread.join(timeout=20)
        return engine

    run.go = go
    yield run
    with TTSEngine._auto_install_lock:
        TTSEngine._auto_install_pending.discard(BACKEND_KOKORO)


def _set_up(monkeypatch, start, *, runtime, espeak=True, fetched_ok=True, wants_gpu=False):
    monkeypatch.setattr(audio_cpp, 'runtime', lambda b: runtime if b == BACKEND_KOKORO else None)
    monkeypatch.setattr(audio_cpp, 'wants_gpu_build', lambda b: wants_gpu, raising=False)
    monkeypatch.setattr(audio_cpp, 'wire_worker', lambda b: bool(runtime))
    monkeypatch.setattr(audio_cpp, 'can_set_up', lambda b: espeak and b == BACKEND_KOKORO)
    monkeypatch.setattr(audio_cpp, 'install',
                        lambda b: start.installs.append(b) or fetched_ok)


@pytest.mark.parametrize('demoted', [False, True], ids=['in-use', 'demoted'])
def test_a_voice_already_set_up_gets_nothing_here(start, monkeypatch, demoted):
    """Its worker is pointed at it when the app starts; a demoted one is the
    repaired-voice check's (get_tts_engine starts that one, counted once)."""
    _set_up(monkeypatch, start, runtime={'AUDIOCPP_SERVER': 'x'})
    start.go(demoted=demoted)
    assert start.installs == [] and start.checks == []
    assert start.rechecks == [1]


def test_a_cpu_install_on_a_gpu_machine_is_upgraded_at_the_start_and_checked(start, monkeypatch):
    """Owner 14 Dec (GPU builds approved): a voice already set up on the CPU
    build, on a machine that should take a GPU build, goes through install
    at the start (which fetches the GPU build) and gets the one check, which
    records what a line costs it on its new device."""
    _set_up(monkeypatch, start, runtime={'AUDIOCPP_SERVER': 'x'}, wants_gpu=True)
    start.go()
    assert start.installs == [BACKEND_KOKORO]
    assert start.checks == [BACKEND_KOKORO]


def test_a_voice_fetched_at_the_start_gets_one_check(start, monkeypatch):
    _set_up(monkeypatch, start, runtime=None)
    start.go()
    assert start.installs == [BACKEND_KOKORO]
    assert start.checks == [BACKEND_KOKORO]


def test_a_demoted_voice_fetched_at_the_start_gets_the_repaired_voice_check(start, monkeypatch):
    _set_up(monkeypatch, start, runtime=None)
    start.go(demoted=True)
    assert start.installs == [BACKEND_KOKORO]
    assert start.checks == []
    assert start.rechecks == [1, 1]          # get_tts_engine's, then the fetch's


@pytest.mark.parametrize('espeak, fetched_ok', [(True, False), (False, True)],
                         ids=['fetch-failed', 'no-espeak'])
def test_nothing_fetched_is_not_checked(start, monkeypatch, espeak, fetched_ok):
    _set_up(monkeypatch, start, runtime=None, espeak=espeak, fetched_ok=fetched_ok)
    start.go()
    assert start.installs == ([BACKEND_KOKORO] if espeak else [])
    assert start.checks == []
