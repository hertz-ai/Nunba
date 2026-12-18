"""audio.cpp (github.com/0xShug0/audio.cpp, Apache-2.0, C++ on ggml): a voice
speaks through its server, set up the way llama.cpp is.

Owner 2026-12-14 approved its GPU builds: "yes but not bespoke, shd work in a
brand new installation of nunba in different machine".  Measured that night on
an RTX 3070 Laptop with the face, the 4B, the 0.8B and Whisper loaded and the
card heat-throttled: the CPU build made Kokoro speech 1.95x slower than real
time, the CUDA 12.4 build 4x faster than real time (941 MB of the GPU while
speaking), and the Vulkan build ran on the laptop's Intel graphics (Vulkan
device 0), 1.39x slower than real time.  So the pick is llama.cpp's (NVIDIA:
CUDA; AMD/Intel: Vulkan; no GPU: CPU), and the build that was installed is
written beside it (INSTALL_RECORD): the worker starts the server on it
(AUDIOCPP_BACKEND), and a CPU install on a machine with a GPU fetches the GPU
build once (install, wants_gpu_build).  Where the voice runs at each start,
GPU or CPU, is the worker's placement (HARTOS kokoro_tool), by the room on
the card.

Owner 2026-12-11: "let's quickly wire it similar to how llama.cpp is
autosetup".  English went to Piper because the Python Kokoro runs on the CPU
torch build, which the ladder puts after Piper (owner 2026-12-06: real time
before a voice that is slow on the processor).  The same Kokoro through
audio.cpp's server is not torch, and its measured speed decides its place
(tts_engine._filter_ladder_by_vram_budget).

The voice stays the one backend.  Its HARTOS worker (kokoro_tool) starts the
server as its own child when the worker's environment names the server and
the model (wire_worker), and loads the Python pipeline only when they are not
set up or the server does not start: the venv is the fallback.

The server is set up through LlamaInstaller's own steps: try_download_prebuilt
reads this repo's releases and keeps the asset _select_release_assets picks,
into ~/.nunba/audio.cpp beside ~/.nunba/llama.cpp.  The GGUF is a voice's
model, so it is fetched as DviTTS's is: HARTOS model_storage into the voice's
own model folder (a cut download resumes; never the LLM folder, whose largest
.gguf is loaded as the chat model).  English needs eSpeak-ng: the library and
data the voice's own venv got from Nunba's setup (the espeakng package's
espeakng_loader).  Piper's eSpeak is linked into its espeakbridge module, so
it has no library to name.
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

from llama.llama_installer import LlamaInstaller, home_dir

logger = logging.getLogger(__name__)

#: The voices that speak through audio.cpp once it is set up, by HARTOS engine
#: id: the Hugging Face repo and file of the GGUF each loads.  Owner 2026-12-11
#: approved this download and the CPU build; 2026-12-14 the GPU builds.
GGUF = {
    'kokoro': ('audio-cpp/audio.cpp-gguf', 'Kokoro-82M-GGUF/kokoro-82m-q8_0.gguf'),
}

# engine id -> the environment the worker starts with (runtime), kept while
# every path in it is still on disk.
_FOUND: dict[str, dict[str, str]] = {}
_PATHS = ('AUDIOCPP_SERVER', 'AUDIOCPP_MODEL', 'AUDIOCPP_ESPEAK_LIBRARY', 'AUDIOCPP_ESPEAK_DATA')

#: What an install picked, written beside it and read back by runtime and
#: install.  Never told from the files: the Windows Vulkan build is one
#: static exe, like the CPU one.  An install with no record is the CPU build
#: every install was before the GPU builds were approved.
INSTALL_RECORD = 'nunba_install.json'

#: A card of compute capability 10.0 or newer (Blackwell: RTX 50, B-series)
#: runs only CUDA 12.8 or newer builds.
_CC_OF_NEWER_CARDS = (10, 0)        # a compute capability, not a CUDA version
_CUDA_FOR_NEWER_CARDS = (12, 8)

#: An archive stays on disk while it unpacks to about twice its size: a
#: build fits when the install drive holds three times its archives.
_DISK_FACTOR = 3


def _version(text: str | None) -> tuple[int, int] | None:
    """'8.6' or '13.1' as (8, 6) / (13, 1); None when it is not one
    (package_installer._cuda_level, the one reading of a CUDA level)."""
    from tts.package_installer import _cuda_level
    return _cuda_level((text or '').strip() or None)


class AudioCppInstaller(LlamaInstaller):
    """LlamaInstaller for audio.cpp: its releases, its asset names, its
    server binary, and the record of what was installed.  Downloading and
    extracting are LlamaInstaller's own."""

    RELEASES_REPO = '0xShug0/audio.cpp'

    def __init__(self, install_dir: str | None = None, models_dir: str | None = None):
        super().__init__(install_dir or str(home_dir() / '.nunba' / 'audio.cpp'),
                         models_dir)
        self.picked: tuple[str, str] | None = None   # (tag, accel) of the last pick

    # ── The machine ──────────────────────────────────────────────────

    def _nvidia_smi(self, *args: str) -> str:
        si, cf = self._no_window()
        try:
            return subprocess.run(['nvidia-smi', *args], capture_output=True, text=True,
                                  timeout=10, startupinfo=si, creationflags=cf).stdout
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            # No NVIDIA driver (not found), a hung query (timeout) or output
            # that does not decode: no card facts, as _driver_cuda_version's
            # miss (conf_1215 N-A: this said nothing).
            logger.debug("audio.cpp: nvidia-smi %s gave nothing: %s", ' '.join(args), e)
            return ''

    def _cuda_compute_capability(self) -> tuple[int, int] | None:
        """The first NVIDIA card's compute capability (nvidia-smi), or None."""
        lines = self._nvidia_smi('--query-gpu=compute_cap', '--format=csv,noheader').splitlines()
        return _version(lines[0]) if lines else None

    def _driver_cuda_version(self) -> tuple[int, int] | None:
        """The newest CUDA the installed driver runs, read once per driver by
        HARTOS (vram_manager.driver_cuda_level, as package_installer's
        _driver_cuda), or None when no NVIDIA driver is known."""
        try:
            from integrations.service_tools.vram_manager import driver_cuda_level
        except ImportError:
            logger.debug("audio.cpp: HARTOS's driver CUDA reading is not importable here")
            return None
        return _version(driver_cuda_level())

    def _free_bytes(self) -> int | None:
        """Free space where this installs (core.platform_paths.free_bytes),
        or None when unknown."""
        from core.platform_paths import free_bytes
        try:
            return free_bytes(self.install_dir)
        except OSError:
            return None

    def gpu_facts(self) -> tuple:
        """What decides which build can run here: the GPU kind, and for an
        NVIDIA card its compute capability and its driver's newest CUDA.
        A new driver or a new card is a new answer."""
        kind = self.gpu_available
        if kind != 'cuda':
            return (kind, None, None)
        return (kind, self._cuda_compute_capability(), self._driver_cuda_version())

    # ── The pick ─────────────────────────────────────────────────────

    def _select_release_assets(self, asset_map: dict, tag_name: str) -> tuple:
        """LlamaInstaller._select_release_assets for audio.cpp's names
        (audio-<tag>-bin-<os>-x64-<accel>, cudart beside a CUDA build):
        ``(asset_names, accel)``, remembered in self.picked.

        Windows: NVIDIA takes the lowest CUDA build its card needs and its
        driver runs, with that build's cudart (llama.cpp's pick: the lowest
        is the widest driver range), else Vulkan; AMD/Intel take Vulkan; no
        GPU, the CPU build.  Linux takes Vulkan for any GPU (its CUDA build is
        Colab's), else the CPU build.  Apple silicon takes Metal, an Intel Mac
        the CPU build (Rosetta 2 runs x64 code on arm64, never the other way).
        A build the install drive cannot hold gives way to the next one."""
        gpu = self.gpu_available
        order: list[tuple[list[str], str]] = []
        if 'windows' in self.os_name:
            vulkan = [f'audio-{tag_name}-bin-windows-x64-vulkan.zip']
            if gpu == 'cuda':
                order += [(pair, 'cuda') for pair in self._cuda_builds(asset_map, tag_name)]
                order.append((vulkan, 'vulkan'))
            elif gpu == 'vulkan':
                order.append((vulkan, 'vulkan'))
            order.append(([f'audio-{tag_name}-bin-windows-x64-cpu.zip'], 'cpu'))
        elif 'darwin' in self.os_name:
            if platform.machine().lower() in ('arm64', 'aarch64'):
                order.append(([f'audio-{tag_name}-bin-macos-arm64-metal.tar.gz'], 'metal'))
            else:
                order.append(([f'audio-{tag_name}-bin-macos-x64-cpu.tar.gz'], 'cpu'))
        else:
            if gpu in ('cuda', 'vulkan'):
                order.append(([f'audio-{tag_name}-bin-ubuntu-x64-vulkan.tar.gz'], 'vulkan'))
            order.append(([f'audio-{tag_name}-bin-ubuntu-x64-cpu.tar.gz'], 'cpu'))
        free = None
        for names, accel in order:
            if not all(n in asset_map for n in names):
                continue
            sizes = [(asset_map[n] or {}).get('size') for n in names]
            if all(isinstance(s, int) for s in sizes):
                if free is None:
                    free = self._free_bytes()
                if free is not None and free < _DISK_FACTOR * sum(sizes):
                    logger.info("audio.cpp: %s needs %d MB of disk, %d MB free; next build",
                                names[0], _DISK_FACTOR * sum(sizes) >> 20, free >> 20)
                    continue
            self.picked = (tag_name, accel)
            return names, accel
        return [], 'cpu'

    def _cuda_builds(self, asset_map: dict, tag_name: str) -> list[list[str]]:
        """The Windows CUDA builds this card and driver run, each with its
        cudart, lowest version first."""
        cc = self._cuda_compute_capability()
        driver = self._driver_cuda_version()
        need = _CUDA_FOR_NEWER_CARDS if cc and cc >= _CC_OF_NEWER_CARDS else (0, 0)
        builds = []
        pat = re.compile(rf'^audio-{re.escape(tag_name)}-bin-windows-x64-cuda(\d+)\.(\d+)\.zip$')
        for name in asset_map:
            m = pat.match(name)
            if not m:
                continue
            ver = (int(m.group(1)), int(m.group(2)))
            cudart = f'audio-{tag_name}-cudart-windows-x64-cuda{ver[0]}.{ver[1]}.zip'
            if ver >= need and (driver is None or ver <= driver) and cudart in asset_map:
                builds.append((ver, [name, cudart]))
        return [pair for _, pair in sorted(builds)]

    # ── What was installed ───────────────────────────────────────────

    def installed(self) -> dict:
        """The install record, {} when there is none (or it cannot be read)."""
        try:
            return json.loads((Path(self.install_dir) / INSTALL_RECORD).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}

    def installed_accel(self) -> str:
        return self.installed().get('accel') or 'cpu'

    def write_record(self, **fields) -> None:
        from core.file_cache import atomic_json_write
        record = self.installed()
        record.update(fields)
        path = Path(self.install_dir) / INSTALL_RECORD
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json_write(str(path), record)

    def server_path(self) -> Path:
        """Where try_download_prebuilt puts audiocpp_server on this OS."""
        exe = 'audiocpp_server.exe' if 'windows' in self.os_name else 'audiocpp_server'
        return self.install_dir / 'build' / 'bin' / 'Release' / exe

    def find_server(self) -> str | None:
        """server_path() once try_download_prebuilt has put the server there,
        else None."""
        path = self.server_path()
        return str(path) if path.is_file() else None


def _engine_id(backend: str) -> str:
    from tts.package_installer import registry_engine_id
    return registry_engine_id(backend)


def espeak_library_name() -> str:
    """The eSpeak-ng library file espeakng_loader ships on this OS."""
    if sys.platform == 'win32':
        return 'espeak-ng.dll'
    return 'libespeak-ng.dylib' if sys.platform == 'darwin' else 'libespeak-ng.so'


def _espeak(engine: str) -> tuple[str, str] | None:
    """(library, data folder) of the eSpeak-ng that ``engine``'s own venv got
    from Nunba's setup, or None when it has none."""
    from core.venv_paths import venv_site_packages
    root = Path(venv_site_packages(engine)) / 'espeakng_loader'
    lib = root / espeak_library_name()
    data = root / 'espeak-ng-data'
    if lib.is_file() and (data / 'phontab').is_file():
        return str(lib), str(data)
    return None


def _gguf(engine: str) -> str | None:
    """``engine``'s GGUF where model_storage fetched it, while that download
    is whole (its receipt and its bytes: hf_download_is_complete); else None."""
    from integrations.service_tools.model_storage import model_storage
    name = GGUF[engine][1]
    if not model_storage.hf_download_is_complete(engine, [name]):
        return None
    path = model_storage.get_tool_dir(engine) / name
    return str(path) if path.is_file() else None


def can_set_up(backend: str) -> bool:
    """``backend`` can be set up to speak through audio.cpp here: it has a
    GGUF and its venv has the eSpeak-ng English needs (install fetches the
    rest)."""
    try:
        engine = _engine_id(backend)
        return engine in GGUF and _espeak(engine) is not None
    except Exception:
        return False


def runtime(backend: str) -> dict[str, str] | None:
    """The audio.cpp server, GGUF and eSpeak-ng set up here for ``backend``
    (a Nunba backend name or its engine id), as the environment its worker
    starts with; None when the voice has none or any of them is missing.
    A few stats once found."""
    try:
        engine = _engine_id(backend)
        if engine not in GGUF:
            return None
        found = _FOUND.get(engine)
        if found and all(os.path.exists(p) for k, p in found.items() if k in _PATHS):
            return dict(found)
        _FOUND.pop(engine, None)
        installer = AudioCppInstaller()
        server = installer.find_server()
        espeak = _espeak(engine) if server else None
        model = _gguf(engine) if espeak else None
        if not model:
            return None
        found = {'AUDIOCPP_SERVER': server, 'AUDIOCPP_MODEL': model,
                 'AUDIOCPP_ESPEAK_LIBRARY': espeak[0], 'AUDIOCPP_ESPEAK_DATA': espeak[1],
                 # The build installed (INSTALL_RECORD): the backend the
                 # worker starts the server on when the card has room.
                 'AUDIOCPP_BACKEND': installer.installed_accel()}
        _FOUND[engine] = found
        return dict(found)
    except Exception:
        logger.debug("audio.cpp: %s not resolved", backend, exc_info=True)
        return None


def installed_stamp(backend: str) -> str:
    """The server's and the GGUF's modification stamps, a string that changes
    when either is fetched again; '' when ``backend`` has no audio.cpp set up."""
    env = runtime(backend)
    if not env:
        return ''
    return ':'.join(str(os.stat(env[k]).st_mtime_ns) for k in ('AUDIOCPP_SERVER', 'AUDIOCPP_MODEL'))


def wire_worker(backend: str) -> bool:
    """Name the server, GGUF and eSpeak-ng in the environment of
    ``backend``'s HARTOS worker (its ToolWorker.env, read at each start), as
    package_installer names a venv's python there; a worker that is running
    without them is stopped and starts with them at its next line.  True when
    the worker has them."""
    env = runtime(backend)
    if not env:
        return False
    from tts.package_installer import venv_engine_worker
    worker = venv_engine_worker(_engine_id(backend))
    if worker is None:
        return False
    if any(worker.env.get(k) != v for k, v in env.items()):
        worker.env.update(env)
        worker.stop()
        logger.info("audio.cpp: %s speaks through %s", backend, env['AUDIOCPP_SERVER'])
    return True


def _facts_key(facts: tuple) -> list:
    """gpu_facts as the install record keeps it (JSON lists)."""
    kind, cc, driver = facts
    return [kind, list(cc) if cc else None, list(driver) if driver else None]


def wants_gpu_build(backend: str) -> bool:
    """``backend`` speaks through audio.cpp's CPU build on a machine with a
    GPU whose facts (gpu_facts) no fetch has tried yet: install fetches the
    GPU build for it, once.  Reads no network."""
    try:
        if _engine_id(backend) not in GGUF:
            return False
        installer = AudioCppInstaller()
        if not installer.find_server():
            return False
        record = installer.installed()
        if (record.get('accel') or 'cpu') != 'cpu':
            return False
        facts = _facts_key(installer.gpu_facts())
        if facts[0] in (None, 'none', 'cpu'):
            return False
        return record.get('gpu_tried') != facts
    except Exception:
        logger.debug("audio.cpp: GPU build check for %s failed", backend, exc_info=True)
        return False


def _stop_worker(engine: str) -> None:
    try:
        from tts.package_installer import venv_engine_worker
        worker = venv_engine_worker(engine)
        if worker is not None:
            worker.stop()
    except Exception:
        logger.debug("audio.cpp: stopping %s's worker failed", engine, exc_info=True)


def _fetch(installer: AudioCppInstaller, engine: str, facts: list, *, gpu_only: bool) -> bool:
    """Fetch the build this machine takes into a staging folder beside
    ``installer``'s and swap it in only when it is whole (a server in it),
    stopping the voice's worker first (Windows keeps a running exe's folder).
    With ``gpu_only`` a CPU pick is not swapped in (the CPU build is there).
    True when a build was swapped in, its record written."""
    target = Path(installer.install_dir)
    staging = target.with_name(target.name + '.staging')
    shutil.rmtree(staging, ignore_errors=True)
    stage = AudioCppInstaller(install_dir=str(staging))
    try:
        whole = bool(stage.try_download_prebuilt()) and bool(stage.find_server())
    except Exception as e:
        logger.warning("audio.cpp: the fetch for %s stopped: %s", engine, e)
        whole = False
    tag, accel = stage.picked or (None, 'cpu')
    if gpu_only and stage.picked and accel == 'cpu':
        # This machine has no GPU build to take (none fits its card, driver or
        # disk): not looked for again until its GPU facts change.  A download
        # or swap that failed is tried again at the next start, as llama.cpp's
        # CPU-to-GPU upgrade is (rv_2848 F5: one network drop kept the CPU
        # build until the next driver update).
        installer.write_record(gpu_tried=facts)
    if not whole or (gpu_only and accel == 'cpu'):
        shutil.rmtree(staging, ignore_errors=True)
        return False
    _stop_worker(engine)
    old = target.with_name(target.name + '.old')
    shutil.rmtree(old, ignore_errors=True)
    try:
        if target.exists():
            os.replace(target, old)
        os.replace(staging, target)
    except OSError as e:
        logger.warning("audio.cpp: the %s build could not be put in place: %s", accel, e)
        if not target.exists() and old.exists():
            os.replace(old, target)
        shutil.rmtree(staging, ignore_errors=True)
        return False
    shutil.rmtree(old, ignore_errors=True)
    AudioCppInstaller(install_dir=str(target)).write_record(
        tag=tag, accel=accel, gpu=facts, gpu_tried=facts)
    _FOUND.pop(engine, None)
    logger.info("audio.cpp: the %s build %s is in place for %s", accel, tag, engine)
    return True


def install(backend: str) -> bool:
    """Fetch what is missing of audio.cpp's server (as llama.cpp's is
    fetched, the build this machine takes: _select_release_assets) and
    ``backend``'s GGUF (model_storage, as DviTTS's model is), then wire the
    voice's worker to them.  A CPU build on a machine that should take a GPU
    build (wants_gpu_build) fetches it; while that fails the CPU build speaks
    and the next start tries again, and a machine with no GPU build to take is
    not looked at again until its GPU facts change (_fetch).  True
    when the voice can speak through audio.cpp.  Needs the eSpeak-ng of the
    voice's own venv: without it nothing is fetched."""
    engine = _engine_id(backend)
    if engine not in GGUF:
        return False
    if not _espeak(engine):
        logger.info("audio.cpp: %s not set up: its venv has no eSpeak-ng", backend)
        return False
    installer = AudioCppInstaller()
    if not installer.find_server():
        if not _fetch(installer, engine, _facts_key(installer.gpu_facts()), gpu_only=False):
            logger.warning("audio.cpp: the server was not fetched for %s", backend)
            return False
    elif wants_gpu_build(backend):
        facts = _facts_key(installer.gpu_facts())
        if not _fetch(installer, engine, facts, gpu_only=True):
            logger.info("audio.cpp: no GPU build put in place for %s; its CPU build "
                        "keeps speaking", backend)
    if not _gguf(engine):
        from integrations.service_tools.model_storage import model_storage
        repo, name = GGUF[engine]
        model_storage.download_hf_model(engine, repo, allow_patterns=[name])
        if not _gguf(engine):
            logger.warning("audio.cpp: %s was not fetched for %s", name, backend)
            return False
    return wire_worker(backend)
