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
  * the release asset is the Windows CPU build of audio.cpp's own releases,
    the only one approved; no GPU build is picked, and no other OS gets one;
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
    own (the run's private home is shared by every test in it)."""
    monkeypatch.setattr(audio_cpp, '_FOUND', {})
    monkeypatch.setattr(audio_cpp, 'home_dir', lambda: tmp_path / 'home')


def _installer(os_name='windows', gpu='cuda'):
    inst = audio_cpp.AudioCppInstaller()
    inst.os_name = os_name
    inst._gpu = gpu
    return inst


# ── The release asset ─────────────────────────────────────────────────

@pytest.mark.parametrize('gpu', ['cuda', 'vulkan', 'none'])
def test_windows_gets_the_cpu_build_whatever_the_gpu(gpu):
    assets = {n: {} for n in V098_WINDOWS}
    assert _installer('windows', gpu)._select_release_assets(assets, V098) == (
        ['audio-v0.9.8-bin-windows-x64-cpu.zip'], 'cpu')


@pytest.mark.parametrize('os_name', ['linux', 'darwin'])
def test_no_other_os_gets_a_build(os_name):
    assets = {n: {} for n in V098_WINDOWS}
    assert _installer(os_name)._select_release_assets(assets, V098) == ([], 'cpu')


def test_a_release_without_the_cpu_build_gives_none():
    assets = {n: {} for n in V098_WINDOWS if not n.endswith('-x64-cpu.zip')}
    assert _installer()._select_release_assets(assets, V098) == ([], 'cpu')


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
    inst = _installer()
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

    def server(self):
        fetched.append('server')
        box.lay(espeak=False, model=False)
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


def _set_up(monkeypatch, start, *, runtime, espeak=True, fetched_ok=True):
    monkeypatch.setattr(audio_cpp, 'runtime', lambda b: runtime if b == BACKEND_KOKORO else None)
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
