"""audio.cpp (github.com/0xShug0/audio.cpp, Apache-2.0, C++ on ggml): a voice
speaks through its server on the CPU, set up the way llama.cpp is.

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

import logging
import os
import sys
from pathlib import Path

from llama.llama_installer import LlamaInstaller, home_dir

logger = logging.getLogger(__name__)

#: The voices that speak through audio.cpp once it is set up, by HARTOS engine
#: id: the Hugging Face repo and file of the GGUF each loads.  Owner 2026-12-11
#: approved this download (and the Windows CPU build of the latest release),
#: no other.
GGUF = {
    'kokoro': ('audio-cpp/audio.cpp-gguf', 'Kokoro-82M-GGUF/kokoro-82m-q8_0.gguf'),
}

# engine id -> the environment the worker starts with (runtime), kept while
# every path in it is still on disk.
_FOUND: dict[str, dict[str, str]] = {}


class AudioCppInstaller(LlamaInstaller):
    """LlamaInstaller for audio.cpp: its releases, its asset names, its
    server binary.  Downloading and extracting are LlamaInstaller's own."""

    RELEASES_REPO = '0xShug0/audio.cpp'

    def __init__(self, install_dir: str | None = None, models_dir: str | None = None):
        super().__init__(install_dir or str(home_dir() / '.nunba' / 'audio.cpp'),
                         models_dir)

    def _select_release_assets(self, asset_map: dict, tag_name: str) -> tuple:
        """LlamaInstaller._select_release_assets for audio.cpp's names
        (audio-<tag>-bin-windows-x64-<accel>.zip): ``(asset_names, accel)``.

        Only the CPU build: the owner approved it on 2026-12-11.  The CUDA and
        Vulkan builds (and the cudart archive a CUDA build needs beside it)
        are not approved; their arms go here, on self.gpu_available, when
        they are.  An OS with no approved build gets none, and the voice
        keeps its Python pipeline."""
        if 'windows' in self.os_name:
            cpu = f'audio-{tag_name}-bin-windows-x64-cpu.zip'
            return ([cpu], 'cpu') if cpu in asset_map else ([], 'cpu')
        return [], 'cpu'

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
        if found and all(os.path.exists(p) for p in found.values()):
            return dict(found)
        _FOUND.pop(engine, None)
        server = AudioCppInstaller().find_server()
        espeak = _espeak(engine) if server else None
        model = _gguf(engine) if espeak else None
        if not model:
            return None
        found = {'AUDIOCPP_SERVER': server, 'AUDIOCPP_MODEL': model,
                 'AUDIOCPP_ESPEAK_LIBRARY': espeak[0], 'AUDIOCPP_ESPEAK_DATA': espeak[1]}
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


def install(backend: str) -> bool:
    """Fetch what is missing of audio.cpp's server (as llama.cpp's is
    fetched) and ``backend``'s GGUF (model_storage, as DviTTS's model is),
    then wire the voice's worker to them.  True when the voice can speak
    through audio.cpp.  Needs the eSpeak-ng of the voice's own venv: without
    it nothing is fetched."""
    engine = _engine_id(backend)
    if engine not in GGUF:
        return False
    if not _espeak(engine):
        logger.info("audio.cpp: %s not set up: its venv has no eSpeak-ng", backend)
        return False
    installer = AudioCppInstaller()
    if not installer.find_server() and not installer.try_download_prebuilt():
        logger.warning("audio.cpp: the server was not fetched for %s", backend)
        return False
    if not _gguf(engine):
        from integrations.service_tools.model_storage import model_storage
        repo, name = GGUF[engine]
        model_storage.download_hf_model(engine, repo, allow_patterns=[name])
        if not _gguf(engine):
            logger.warning("audio.cpp: %s was not fetched for %s", name, backend)
            return False
    return wire_worker(backend)
