"""
tts/package_installer.py - Runtime TTS package installer

Installs TTS Python packages into python-embed at runtime.
Three trigger points:
  1. Onboarding (ai_installer) — during setup wizard
  2. First TTS request — auto-install when engine selected but package missing
  3. Conversational — LLM tool or /tts/setup-engine endpoint

Packages are installed into python-embed/Lib/site-packages/ using pip.
CUDA torch swap is handled if GPU detected but torch+cpu is installed.

Progress is pushed to the chat view via broadcast_sse_event so the user
sees real-time download status.
"""
import importlib
import importlib.util
import io
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

# Single source of truth for the probe-err file path — the writer
# (`tts._torch_probe._write_probe_err`) and the readers/context
# builders below all use this so the path formula cannot drift.
from tts._overlay_bundle import (
    _bundle_needs,
    _dist_key,
    _packaging,
    _site_dists,
)
from tts._overlay_bundle import drain_report as _drain_sweep_report
from tts._torch_probe import probe_err_path

logger = logging.getLogger('NunbaTTSInstaller')

# Packages a pip run can break WITHOUT naming them: pip aborting on a
# locked .pyd mid-operation leaves every package in that run truncated.
# 2026-08-25: yaml lost error.py to a constraints run that named neither
# yaml nor numpy; yaml/torch/numpy/ctranslate2 torn over three days.
# Dotted entries verify a submodule the tear pattern deletes first.
# filelock: 2026-08-27 tear kept __init__/_api (top-level import passes)
# but deleted the 7 async/typed modules — _async is the canary for that.
_COLLATERAL_CRITICAL = ('yaml', 'yaml.error', 'numpy', 'torch',
                        'ctranslate2', 'einops', 'filelock',
                        'filelock._async')

# huggingface_hub 0.29+ removes is_offline_mode needed by transformers <5.x
# Re-exported from here for any caller that depends on the constant; the
# canonical pin lives in HARTOS's tts_router._HF_HUB_PIN now.
_HF_HUB_PIN = 'huggingface_hub>=0.27.0,<0.29.0'

# ─── Backend → pip packages needed (in install order) ──────────────────
#
# The actual install plan for each engine is OWNED BY HARTOS via
# TTSEngineSpec.pip_install_plan in
# integrations/channels/media/tts_router.py.  HARTOS already declares
# required_package + tool_module per engine; the install plan belongs
# alongside that knowledge so adding a new engine doesn't require
# parallel edits in two repos that drift.
#
# This module re-exports the same dict shape Nunba's existing callers
# expect ({backend_id: [pip_specs...]}), populated from HARTOS at
# import time, plus a thin name-alias layer for the two engines that
# Nunba historically called by different names (chatterbox_multilingual
# vs chatterbox_ml; f5 vs f5_tts) and the bundled-only engines that
# don't appear in HARTOS's registry (piper, luxtts).
#
# If the HARTOS import fails (cx_Freeze tracer edge case where the
# sibling repo isn't yet mounted), we fall back to the legacy hardcoded
# dict — the user-visible behaviour stays the same instead of erroring
# at module-load.

# Nunba-side aliases for legacy backend names (Nunba_id -> HARTOS_id).
# Drop entry if HARTOS gets renamed; add entry if Nunba's UI keeps
# calling an engine by an old name for back-compat.
_NUNBA_TO_HARTOS_BACKEND = {
    'chatterbox_multilingual': 'chatterbox_ml',
    'f5':                      'f5_tts',
}


def registry_engine_id(backend: str) -> str:
    """The HARTOS engine registry id for an engine name.

    Nunba still calls two engines by older names ('f5' for 'f5_tts',
    'chatterbox_multilingual' for 'chatterbox_ml').  An engine's install
    plan, venv, worker and install lock are all kept under its registry
    id, so every place that looks one of those up by name asks here
    first.  Any other name already is its registry id and comes back as
    it is.  The one place a name is resolved; the aliases stay in
    _NUNBA_TO_HARTOS_BACKEND above."""
    return _NUNBA_TO_HARTOS_BACKEND.get(backend, backend)

# Backends Nunba ships bundled (piper voices in python-embed, luxtts
# in HARTOS image) — no pip install needed; keys must still appear in
# BACKEND_PACKAGES so callers iterating it see the full surface.
_BUNDLED_ONLY_BACKENDS = ('piper', 'luxtts')

# Legacy hardcoded plan — used as fallback ONLY when HARTOS import
# fails at module load.  The HARTOS-owned plan is the source of truth
# whenever the import succeeds (almost always).
_LEGACY_BACKEND_PACKAGES_FALLBACK = {
    # Mirrors HARTOS _CHATTERBOX_PIP_PLAN — chatterbox-tts upstream
    # omits multiple runtime imports from install_requires.  See
    # HARTOS tts_router.py for the full list of transitives the
    # self-heal loop covers single-package-at-a-time at runtime
    # (omegaconf / conformer / diffusers / s3tokenizer / einops
    # surface in that order on a fresh install; not pre-installed
    # together because of the --no-build-isolation parallel-build
    # race observed 2026-04-28).
    'chatterbox_turbo':        [_HF_HUB_PIN, 'torchaudio', 'chatterbox-tts', 'librosa', 'soundfile', 'resemble-perth'],
    'chatterbox_multilingual': [_HF_HUB_PIN, 'torchaudio', 'chatterbox-tts', 'librosa', 'soundfile', 'resemble-perth'],
    'indic_parler':            [],
    'cosyvoice3':              [],
    'f5':                      ['torchaudio', 'f5-tts'],
    'piper':                   [],
    'kokoro':                  [_HF_HUB_PIN, 'kokoro', 'espeakng'],
    'luxtts':                  [],
    'pocket_tts':              ['pocket-tts'],
}


def _hartos_engine_registry() -> dict:
    """Single-call import of HARTOS's ENGINE_REGISTRY with a
    well-defined empty-dict fallback on import error.

    cx_Freeze can occasionally land Nunba into a state where
    integrations/* isn't yet on sys.path (build phase, partial install).
    The HARTOS-derived dicts below all degrade gracefully when this
    function returns {} — install paths use the legacy fallback dict,
    which keeps onboarding functional but drifts."""
    try:
        from integrations.channels.media.tts_router import ENGINE_REGISTRY
        return dict(ENGINE_REGISTRY)
    except Exception as exc:  # noqa: BLE001 — broad on purpose
        logger.warning(
            "HARTOS tts_router import failed; falling back to legacy "
            "engine dicts (engine drift risk). reason=%s", exc,
        )
        return {}


def _build_backend_packages_from_hartos() -> dict:
    """{backend_id: [pip_specs...]} for engines that install into the
    MAIN interpreter (install_target == 'main').

    Skips engines routed elsewhere (venv / bundled / cloud / git_clone)
    so a caller that does `pip install BACKEND_PACKAGES[backend]`
    against a venv'd engine doesn't accidentally contaminate the main
    interpreter with parler/chatterbox deps.

    Includes Nunba-side aliases (chatterbox_multilingual, f5) for
    legacy callers + the bundled-only entries (piper, luxtts) so the
    keyspace covers what every existing Nunba caller expects.

    Empty `[]` for venv / bundled / cloud / git_clone engines —
    callers iterating BACKEND_PACKAGES see them but get a no-op
    install plan, matching the prior Nunba behavior for indic_parler."""
    registry = _hartos_engine_registry()
    if not registry:
        return dict(_LEGACY_BACKEND_PACKAGES_FALLBACK)

    out: dict[str, list[str]] = {}
    for engine_id, spec in registry.items():
        target = getattr(spec, 'install_target', 'main')
        # Engines that DON'T install into the main interpreter still
        # appear here (with an empty plan) for keyspace compatibility
        # with existing Nunba callers iterating the dict.  The
        # install_backend_packages() router below uses install_target
        # to decide what install path to actually take.
        if target == 'main':
            out[engine_id] = list(spec.pip_install_plan)
        else:
            out[engine_id] = []

    for nunba_name, hartos_name in _NUNBA_TO_HARTOS_BACKEND.items():
        if hartos_name in out:
            out[nunba_name] = list(out[hartos_name])

    for engine_id in _BUNDLED_ONLY_BACKENDS:
        out.setdefault(engine_id, [])

    return out


def _build_backend_venv_packages_from_hartos() -> dict:
    """{backend_id: [pip_specs...]} for engines that install into their
    OWN private venv (install_target == 'venv').

    Mirrors HARTOS's TTSEngineSpec.pip_install_plan for venv engines,
    so the Nunba-side BACKEND_VENV_PACKAGES literal goes away and the
    install plan + venv-routing decision both live in HARTOS.

    Falls back to a hand-maintained dict (currently parler-only) when
    HARTOS isn't importable, same as BACKEND_PACKAGES does."""
    registry = _hartos_engine_registry()
    if not registry:
        # Hand-maintained venv plan as fallback.  Kept minimal — only
        # parler today, matching the prior Nunba state.
        return {
            'indic_parler': [
                'colorama>=0.4.6', 'tqdm>=4.65',
                'transformers==4.46.1',
                'torch', 'torchaudio',
                'sentencepiece', 'descript-audio-codec',
                'parler-tts==0.2.2', 'soundfile',
                _HF_HUB_PIN,
            ],
        }

    out: dict[str, list[str]] = {}
    for engine_id, spec in registry.items():
        target = getattr(spec, 'install_target', 'main')
        if target == 'venv':
            out[engine_id] = list(spec.pip_install_plan)
    return out


BACKEND_PACKAGES = _build_backend_packages_from_hartos()

# Backends routed into their OWN venv under ~/Documents/Nunba/data/venvs/
# (see tts/backend_venv.py).  Each venv's dep set is independent and may
# pin conflicting transformers / torch versions without contaminating
# the main interpreter or each other.
#
# Source of truth lives in HARTOS — TTSEngineSpec.install_target='venv'
# selects an engine for venv routing, and TTSEngineSpec.pip_install_plan
# is the plan that lands in the venv.  This dict is now derived state.
#
# Today only `indic_parler` qualifies (parler-tts 0.2.2 hard-pins
# transformers<4.47, conflicts with main's 5.1.0).  Migrating
# chatterbox / cosyvoice / f5 / kokoro / omnivoice into their own
# venvs is a follow-up task per engine — flip install_target='venv'
# in HARTOS and set `tool.python_exe = backend_venv.ensure_venv(<engine>)`
# on the engine's HARTOS ToolWorker (see #53).  No per-engine
# Nunba-side worker file is needed: gpu_worker._dispatch_and_run
# spawns the HARTOS tool directly under the venv's python.
BACKEND_VENV_PACKAGES = _build_backend_venv_packages_from_hartos()


def _tool_module_attr(engine: str, field: str):
    """What ``engine``'s HARTOS registry spec names in ``field`` (its
    tool_worker_attr or tool_placement), looked up on the spec's
    tool_module; None when the spec names none or the module cannot be
    imported.  The one resolver of those names (conf_1215 F-PLACE)."""
    try:
        spec = _hartos_engine_registry().get(engine)
        name = getattr(spec, field, None) if spec else None
        if name and spec.tool_module:
            return getattr(importlib.import_module(spec.tool_module), name, None)
    except Exception as exc:
        logger.debug("no %s found for %s: %s", field, engine, exc)
    return None


# Boot-time wire: for every venv-eligible engine whose venv already
# exists on disk (created by a prior install), point the HARTOS
# ToolWorker's python_exe at the venv's python.  Without this the
# install-time wire (line ~1313) only persists for the install
# Python's lifetime — next boot, worker resets to python-embed
# default and synth subprocess hits the same version conflicts.
# `is_venv_healthy(backend)` is non-creating: skips engines whose
# venv hasn't been built yet (those wire later, at install time).
def venv_engine_worker(engine: str):
    """The HARTOS ToolWorker that runs ``engine`` (its registry spec's
    tool_module.tool_worker_attr), or None.  Also asked by tts.audio_cpp,
    which points the same worker at audio.cpp's server, from
    _wire_existing_venv_workers below while this module is still loading
    (so it is defined above it)."""
    return _tool_module_attr(engine, 'tool_worker_attr')


def venv_engine_placement(engine: str) -> str | None:
    """Where HARTOS runs ``engine``'s worker now: the answer of the function
    its registry spec names in tool_placement (kokoro_tool.kokoro_placement:
    'gpu', 'cpu', or None when it cannot tell); None for a spec that names
    none.  The voice order asks it rather than re-deriving the rule, whose
    copies drifted (conf_1215 F-PLACE; rv_471c A, rv_bea1 A2)."""
    place = _tool_module_attr(engine, 'tool_placement')
    return place() if place is not None else None


def _wire_existing_venv_workers() -> None:
    registry = _hartos_engine_registry()
    if not registry or not BACKEND_VENV_PACKAGES:
        return
    try:
        from tts.backend_venv import _python_exe_in, is_venv_healthy, venv_path
    except Exception:
        return
    for backend in BACKEND_VENV_PACKAGES:
        spec = registry.get(backend)
        if spec is None or not getattr(spec, 'tool_module', None) \
                or not getattr(spec, 'tool_worker_attr', None):
            continue
        if not is_venv_healthy(backend):
            continue  # venv not yet created — install-time wire handles it
        try:
            import importlib
            worker = getattr(
                importlib.import_module(spec.tool_module),
                spec.tool_worker_attr, None)
            if worker is not None:
                worker.python_exe = str(_python_exe_in(venv_path(backend)))
        except Exception as _e:
            logger.debug("boot wire skipped for %s: %s", backend, _e)
    # A voice set up to speak through audio.cpp: its worker is pointed at the
    # server here too, beside its python (tts.audio_cpp, owner 2026-12-11).
    try:
        from tts import audio_cpp
        for engine in audio_cpp.GGUF:
            audio_cpp.wire_worker(engine)
    except Exception as _e:
        logger.debug("audio.cpp boot wire skipped: %s", _e)


_wire_existing_venv_workers()


def get_install_target(backend: str) -> str:
    """Return the install_target string ('main' | 'venv' | 'bundled' |
    'cloud' | 'git_clone') HARTOS declares for this backend.

    Defaults to 'main' if the engine isn't in HARTOS's ENGINE_REGISTRY
    (matches the dataclass default; preserves Nunba's prior behavior
    for any legacy backend ID a caller might still address)."""
    # A Nunba name ('chatterbox_multilingual') is looked up by its
    # registry id ('chatterbox_ml').
    spec = _hartos_engine_registry().get(registry_engine_id(backend))
    return getattr(spec, 'install_target', 'main') if spec is not None else 'main'

# pip package name → import name (for verification)
#
# Required when the PyPI distribution name doesn't map cleanly to the
# Python import name via the default `dash→underscore` rule
# _canonical_import_name applies.  Without an entry here the verify
# step asks `find_spec('<wrong_name>')`, returns False on a perfectly
# successful install, and reports "Some packages installed for
# <backend>" → user sees "<engine> setup failed".
#
# How to add a new entry:
#   1. The pip name is whatever appears in the HARTOS pip_install_plan
#      (e.g. 'resemble-perth')
#   2. The import name is what `import X` would actually use (e.g.
#      `perth`).  Find this by running `python -c "import perth;
#      print(perth.__file__)"` after the package installs, OR by
#      checking the package's source layout on PyPI / GitHub
#      (top-level dir under src/ or the project root).
_PIP_TO_IMPORT = {
    'chatterbox-tts':        'chatterbox',
    'parler-tts':            'parler_tts',
    'f5-tts':                'f5_tts',
    'torchaudio':            'torchaudio',
    'descript-audio-codec':  'dac',
    'descript-audiotools':   'audiotools',
    'tensorboard':           'tensorboard',
    'kokoro':                'kokoro',
    'espeakng':              'espeakng',
    'pocket-tts':            'pocket_tts',
    'resemble-perth':        'perth',     # ResembleAI watermark lib —
                                          # PyPI dist=resemble-perth
                                          # but `import perth` (no
                                          # `resemble_` prefix in the
                                          # source layout)
    # XTTS-v2 (idiap coqui-tts fork) and what it imports.  Measured
    # 2026-09-20 on the installed build: the worker said "No module named
    # 'coqpit'", the self-heal pip-installed the PyPI package `coqpit` (the
    # abandoned original), and coqui-tts then refused to import at all
    # ("switched to a forked version of Coqpit ... pip install
    # coqpit-config").  The table is read in BOTH directions:
    # `_canonical_import_name` (verify an install) and
    # `pip_name_for_import` (heal a missing import).
    'coqui-tts':             'TTS',
    'coqpit-config':         'coqpit',
    'coqui-tts-trainer':     'trainer',
    'melotts':               'melo',
    'pyyaml':                'yaml',
    # HARTOS's trending-songs worker venv (integrations/trends/daily_job.py
    # WORKER_PACKAGES, installed by backend_venv.install_into_venv, which
    # verifies each spec by this name).  Without these three a good install
    # read as failed, so the worker had gone unpinned (review of HARTOS
    # c17513ec4); the self-heal direction gets the right distribution too.
    'pysocks':               'socks',
    'pillow':                'PIL',
    'pycryptodomex':         'Cryptodome',
}

# Human-readable names for progress messages.  Must cover the full
# keyspace of BACKEND_PACKAGES (which now includes HARTOS-canonical
# names like chatterbox_ml + f5_tts + omnivoice + espeak + makeittalk
# in addition to Nunba's legacy keys), enforced by
# TestConstants.test_display_names_match_backends.
BACKEND_DISPLAY_NAMES = {
    # Legacy Nunba names (kept for the UI surface)
    'chatterbox_turbo':        'Chatterbox Turbo (English, expressive)',
    'chatterbox_multilingual': 'Chatterbox Multilingual (23 languages)',
    'indic_parler':            'Indic Parler TTS (21 Indian languages + English)',
    'cosyvoice3':              'CosyVoice3 (9 international languages)',
    'f5':                      'F5-TTS (voice cloning)',
    'piper':                   'Piper TTS (CPU fallback)',
    'kokoro':                  'Kokoro 82M (CPU/GPU, multilingual)',
    'luxtts':                  'LuxTTS (CPU, English voice-clone)',
    'pocket_tts':              'Pocket TTS (CPU, English voice-clone)',
    # HARTOS-canonical names exposed via BACKEND_PACKAGES — same
    # display strings as their Nunba aliases so users see one name
    # whichever entry-point the request hits.
    'chatterbox_ml':           'Chatterbox Multilingual (23 languages)',
    'f5_tts':                  'F5-TTS (voice cloning)',
    'omnivoice':               'OmniVoice (646 languages, voice clone)',
    'espeak':                  'eSpeak NG (CPU last-resort fallback)',
    'makeittalk':              'MakeItTalk (cloud, English)',
    # HARTOS engines added after this dict's last refresh.  Keep
    # alphabetised within this block so future drifts are obvious.
    # TestConstants.test_display_names_match_backends pins the
    # complete keyspace — add new engines here AND add a real
    # display string (no auto-generation) so progress callbacks
    # surface a sensible label.
    'dvitts_nano':             'DviTTS-Nano (6 Indian languages, CPU)',
    'melotts':                 'MeloTTS (6 languages, neural)',
    'mms_tts':                 'MMS-TTS (50+ languages via VITS)',
    'neutts_air':              'NeuTTS Air (English, on-device voice clone)',
    'xtts_v2':                 'XTTS-v2 (17 languages, voice clone)',
}

# Lock to prevent concurrent installs (in-process)
_install_lock = threading.Lock()
_installing = {}  # backend → True while installing

# File-based lock to prevent concurrent pip installs ACROSS process
# restarts.  Without this, each Nunba boot stacks another pip process
# on top of the one still downloading from the prior boot — 3 concurrent
# 2.5GB downloads racing for disk (observed 2026-04-16).
_INSTALL_LOCK_DIR = os.path.join(os.path.expanduser('~'), '.nunba')
_INSTALL_LOCK_STALE_S = 3600  # 60 min — the CUDA torch wheel is 2.5 GB; a slow
                              # network legitimately holds the lock far past 15 min,

# How long to WAIT for an in-flight cuda_torch install before reporting
# in-progress. The wheel is ~2.5GB and observed installs run ~8 min, so this
# must exceed a realistic download or we are back to downgrading early.
_CUDA_TORCH_LOCK_WAIT_S = 15 * 60

# Marker prefix meaning "not done yet, and NOT a capability failure". Callers
# must not downgrade to a CPU path on a message carrying this.
INSTALL_IN_PROGRESS = 'in-progress: '
                              # and expiring it early lets a second boot stack a
                              # concurrent 2.5 GB download on the first (observed).


def _acquire_file_lock(name: str) -> bool:
    """Acquire a file-based lock.  Returns True if acquired, False if
    another process holds it (and it's not stale)."""
    os.makedirs(_INSTALL_LOCK_DIR, exist_ok=True)
    lock_file = os.path.join(_INSTALL_LOCK_DIR, f'.{name}.lock')
    try:
        if os.path.exists(lock_file):
            age = time.time() - os.path.getmtime(lock_file)
            if age < _INSTALL_LOCK_STALE_S:
                # Lock is fresh — another process is installing
                try:
                    pid = int(open(lock_file).read().strip())
                    # Check if the PID is still alive (Windows-specific)
                    import subprocess as _sp

                    from tts._subprocess import hidden_startupinfo

                    # Without these flags this probe pops a REAL console window.
                    # The frozen app is GUI-subsystem and owns no console, so
                    # Windows allocates a fresh VISIBLE one for every console
                    # child (measured: visible ConsoleWindowClass count 1 -> 2;
                    # with the flags it stays at 1).  `_acquire_file_lock` is
                    # polled — install_gpu_torch retries it every 5s for up to
                    # _CUDA_TORCH_LOCK_WAIT_S — so one naked spawn became a
                    # repeating flash.  Same helper the pip spawns below use.
                    _si, _cf = hidden_startupinfo()
                    _r = _sp.run(['tasklist', '/FI', f'PID eq {pid}'],
                                 capture_output=True, text=True, timeout=5,
                                 startupinfo=_si, creationflags=_cf)
                    if str(pid) in _r.stdout:
                        logger.info(f"Install lock '{name}' held by PID {pid} (age {age:.0f}s)")
                        return False
                except Exception:
                    pass  # PID check failed — treat as stale
            # Lock is stale — remove and re-acquire
            logger.info(f"Removing stale install lock '{name}' (age {age:.0f}s)")
        with open(lock_file, 'w') as f:
            f.write(str(os.getpid()))
        return True
    except Exception as e:
        logger.debug(f"File lock error for '{name}': {e}")
        return True  # Fail open — better to risk a duplicate than block forever


def _release_file_lock(name: str):
    """Release the file-based lock."""
    lock_file = os.path.join(_INSTALL_LOCK_DIR, f'.{name}.lock')
    try:
        if os.path.exists(lock_file):
            # Only release if we own it
            pid = int(open(lock_file).read().strip())
            if pid == os.getpid():
                os.remove(lock_file)
    except Exception:
        pass


def get_python_embed_dir() -> str | None:
    """Find python-embed directory relative to the running app."""
    if getattr(sys, 'frozen', False):
        # Frozen build: python-embed is sibling of the exe
        app_dir = os.path.dirname(sys.executable)
    else:
        # Dev: python-embed is in project root
        app_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    embed_dir = os.path.join(app_dir, 'python-embed')
    if os.path.isdir(embed_dir):
        return embed_dir
    return None


def get_embed_python() -> str | None:
    """Get path to python-embed's Python executable."""
    embed_dir = get_python_embed_dir()
    if not embed_dir:
        return None
    python_exe = os.path.join(embed_dir, 'python.exe')
    if os.path.isfile(python_exe):
        return python_exe
    # Linux/Mac
    python_bin = os.path.join(embed_dir, 'bin', 'python3')
    if os.path.isfile(python_bin):
        return python_bin
    return None


def get_embed_site_packages() -> str | None:
    """Get python-embed site-packages path."""
    embed_dir = get_python_embed_dir()
    if not embed_dir:
        return None
    sp = os.path.join(embed_dir, 'Lib', 'site-packages')
    if os.path.isdir(sp):
        return sp
    return None


def _canonical_import_name(pkg_spec: str) -> str:
    """Convert a pip requirement spec into the importable module name.

    Handles version specifiers (``huggingface_hub>=0.27.0,<0.29.0`` →
    ``huggingface_hub``) and pip→import aliasing (``chatterbox-tts`` →
    ``chatterbox``) in a single pass.  Single source of truth — callers
    who need to ask "is this pip package importable?" MUST go through
    this helper.  See J67 regression: previously version specifiers
    leaked into ``importlib.util.find_spec`` which raises
    ``ModuleNotFoundError`` on strings like ``huggingface_hub>=0``.
    """
    bare = re.split(r'[<>=!~]', pkg_spec, maxsplit=1)[0].strip()
    return _PIP_TO_IMPORT.get(bare, bare.replace('-', '_'))


def pip_name_for_import(import_name: str) -> str:
    """The distribution to pip-install for a missing top-level import.

    The inverse of ``_canonical_import_name`` over the same table, so the
    two directions cannot drift: ``coqpit`` -> ``coqpit-config``,
    ``TTS`` -> ``coqui-tts``.  A name the table does not know is returned
    unchanged; pip reads ``lazy_loader`` and ``lazy-loader`` as the same
    project, so that is the right default.  Both self-heal paths (this
    module's ``_self_heal_missing_transitives`` and HARTOS's
    ``gpu_worker._maybe_self_heal_from_line``) resolve through here.
    """
    top = (import_name or '').split('.')[0]
    for pip_name, module in _PIP_TO_IMPORT.items():
        if module == top:
            return pip_name
    return top


def is_package_installed(import_name: str) -> bool:
    """Check if a Python package is importable."""
    return importlib.util.find_spec(import_name) is not None


#: The secondary-drive root install_gpu_torch uses when C: is full.
_D_DRIVE_ROOT = os.path.join('D:\\', '.nunba')


def _private_d_drive_sites() -> list:
    """The D: site-packages as a one-item list when it and its parent are
    private to this user (tts._private_dir.is_private_dir), else []."""
    from tts._private_dir import is_private_dir
    sp = os.path.join(_D_DRIVE_ROOT, 'site-packages')
    if (os.path.isdir(sp) and is_private_dir(_D_DRIVE_ROOT)
            and is_private_dir(sp)):
        return [sp]
    return []


def _make_private_d_drive_site() -> bool:
    """Create the D: root private to this user, then site-packages inside it
    (inheriting that ACL).  True only when both read back as private."""
    from tts._private_dir import is_private_dir, make_private_dir
    if not make_private_dir(_D_DRIVE_ROOT):
        return False
    sp = os.path.join(_D_DRIVE_ROOT, 'site-packages')
    try:
        os.makedirs(sp, exist_ok=True)
    except OSError as exc:
        logger.warning("CUDA torch: could not create %s (%s)", sp, exc)
        return False
    return is_private_dir(sp)


def is_cuda_torch() -> bool:
    """Check if CUDA torch exists — checks user site-packages first.

    The frozen build ships a torch 0.0.0 stub at python-embed/ which shadows
    the real CUDA torch at ~/.nunba/site-packages/. Check the file on disk
    rather than importing (which would find the stub).
    """
    # Check both C: and D: site-packages (CUDA torch may be on secondary
    # drive when C: is too small for the 2.5GB install).  The D: one counts
    # only when it is private to this user, the rule python-embed's hook
    # applies before any worker loads from it (tts._private_dir).
    for _sp in [get_user_site_packages()] + _private_d_drive_sites():
        user_torch = os.path.join(_sp, 'torch', 'version.py')
        if os.path.isfile(user_torch):
            try:
                with open(user_torch) as f:
                    content = f.read()
                if '+cu' in content:
                    return True
            except Exception:
                pass
    # Fallback: try import (works when not in frozen build)
    try:
        import torch
        return torch.cuda.is_available()
    except (ImportError, AttributeError):
        return False


# The CUDA libraries ctranslate2 loads for a decode, per platform: cuBLAS
# lazily at the first encode, cuDNN for the encoder's convolutions.  These are
# what install_gpu_ctranslate2 provides (nvidia-cublas-cu12,
# nvidia-cudnn-cu12==9.*).  No entry (macOS) means no CUDA build to probe.
_CT2_CUDA_LIBRARIES = {
    'win32': ('cublas64_12.dll', 'cudnn64_9.dll'),
    'linux': ('libcublas.so.12', 'libcudnn.so.9'),
}

# Runs in the child: exit 0 only when ctranslate2 sees a CUDA device AND every
# library named in argv loads.  winmode=0 is plain LoadLibrary, which searches
# PATH the way ctranslate2's own lazy load does (ctypes' default does not
# search PATH).  ctranslate2 is imported first so a library its package
# already loaded (cudnn64_9.dll ships inside it on Windows) resolves.
_CT2_CUDA_PROBE = (
    "import ctypes, sys\n"
    "import ctranslate2\n"
    "if ctranslate2.get_cuda_device_count() < 1:\n"
    "    sys.exit('no CUDA device')\n"
    "kw = {'winmode': 0} if sys.platform == 'win32' else {}\n"
    "for name in sys.argv[1:]:\n"
    "    ctypes.CDLL(name, **kw)\n"
)


def is_cuda_ctranslate2() -> bool:
    """True when faster-whisper's engine can decode on CUDA here: ctranslate2
    sees a CUDA device and the cuBLAS / cuDNN libraries it loads are loadable.
    False means the runtime ``install_gpu_ctranslate2`` provides is missing.

    Asked of the interpreter the STT worker runs on
    (``core.venv_paths.venv_creator_python`` -- python-embed on the frozen
    build, whose sitecustomize sets up the worker's PATH), in a child
    process, never in this one: importing ctranslate2 here is what made
    ``_run_pip`` defer the very install this gates ("install deferred:
    ['ctranslate2'] are loaded in this process", every boot, 2026-09-25..27).

    Until 2026-09-28 this tested ``'cuda' in get_supported_compute_types
    ('cuda')``: a set of compute types never holds the device name (measured
    on the installed python-embed: 'cuda' in it False, device count 1), so it
    read "no CUDA" on every box and the install ran, and failed, every boot.
    The worker's own gate (HARTOS whisper_tool) asks only for a device and
    falls back to CPU when a decode then fails; this one also asks for the
    libraries, because providing them is the install's whole job.

    Never raises: it gates installs on the boot path, so anything that stops
    the child from answering (HARTOS core not importable, no worker python,
    a spawn or result that fails in any way) reads False and is logged at
    WARNING with the reason.
    """
    try:
        from core.subprocess_safe import run_bounded
        from core.venv_paths import venv_creator_python
    except ImportError as exc:
        logger.warning("is_cuda_ctranslate2: HARTOS core not importable (%s); "
                       "reading as not usable", exc)
        return False
    try:
        python_exe = venv_creator_python()
        if not python_exe:
            return False
        libraries = _CT2_CUDA_LIBRARIES.get(sys.platform, ())
        result = run_bounded([python_exe, '-c', _CT2_CUDA_PROBE, *libraries],
                             timeout=60)
        if result.returncode != 0:
            logger.info("CUDA ctranslate2 runtime not usable (%s): %s",
                        'timed out' if result.timed_out
                        else f'rc={result.returncode}',
                        (result.stderr or '').strip()[-300:])
            return False
        return True
    except Exception as exc:  # noqa: BLE001 -- the gate must never crash boot
        logger.warning("is_cuda_ctranslate2: the probe could not answer "
                       "(%s: %s); reading as not usable",
                       type(exc).__name__, exc)
        return False


def _version_py(site_packages: str | None, package: str = 'torch') -> str | None:
    """``__version__`` from ``<site_packages>/<package>/version.py``, read as
    text with nothing imported ('2.6.0+cpu').  torch, torchaudio and
    torchvision all write one.  None when the file or the line is not there."""
    if not site_packages:
        return None
    path = os.path.join(site_packages, package, 'version.py')
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                if line.startswith('__version__'):
                    return line.split('=', 1)[1].strip().strip('\'"') or None
    except (OSError, IndexError):
        pass
    return None


def get_torch_variant(site_packages: str | None = None) -> str:
    """Return 'cpu', 'cu124', etc. from ``<site_packages>/torch/version.py``.

    ``site_packages`` defaults to the user site, and only then does an absent
    or unmarked file fall back to importing torch in this process.  Given
    another folder (a voice venv's site-packages), nothing is imported:
    'none' when it holds no torch, 'unknown' when its build is not marked.
    """
    ver = _version_py(site_packages or get_user_site_packages(), 'torch')
    if ver and '+cpu' in ver:
        return 'cpu'
    if ver and '+cu' in ver:
        return ver.split('+')[1]
    if site_packages:
        return 'none' if ver is None else 'unknown'
    try:
        import torch
        ver = torch.__version__
        if '+cpu' in ver:
            return 'cpu'
        if '+cu' in ver:
            return ver.split('+')[1]
        return 'unknown'
    except ImportError:
        return 'none'


def has_nvidia_gpu() -> bool:
    """Check if NVIDIA GPU is available via nvidia-smi."""
    try:
        from tts._subprocess import hidden_startupinfo
        si, cf = hidden_startupinfo()
        result = subprocess.run(
            ['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'],
            capture_output=True, text=True, timeout=5,
            startupinfo=si, creationflags=cf,
        )
        return result.returncode == 0 and result.stdout.strip() != ''
    except Exception:
        return False


def get_user_site_packages() -> str:
    """Get user-writable site-packages directory at ~/.nunba/site-packages/.

    This is where runtime pip installs go — Program Files is read-only
    for non-admin users. Added to sys.path at startup.
    """
    sp = os.path.join(Path.home(), '.nunba', 'site-packages')
    os.makedirs(sp, exist_ok=True)
    return sp


def ensure_user_site_on_path():
    """Add ~/.nunba/site-packages/ to sys.path and set up DLL directories.

    Must run before any torch import — the CUDA torch installed at runtime
    lives here, and its DLLs need to be discoverable.
    """
    sp = get_user_site_packages()
    if sp not in sys.path:
        sys.path.insert(0, sp)
    # The private D: site is where an install goes when C: has no room (the
    # CUDA-torch fallback, the crawl4ai setup).  Nothing put it on sys.path,
    # so a package installed there was never importable.  It goes AFTER the
    # C: site: a package present in both is still the C: copy.
    for _d_sp in _private_d_drive_sites():
        if _d_sp not in sys.path:
            sys.path.append(_d_sp)
    # Windows: add torch/lib to DLL search path for CUDA DLLs
    if sys.platform == 'win32':
        _torch_lib = os.path.join(sp, 'torch', 'lib')
        if os.path.isdir(_torch_lib):
            try:
                os.add_dll_directory(_torch_lib)
            except Exception:
                pass
            if _torch_lib not in os.environ.get('PATH', ''):
                os.environ['PATH'] = _torch_lib + os.pathsep + os.environ.get('PATH', '')


def pip_made_progress(prev_io, cur_io) -> bool:
    """Did the child process actually move bytes between two samples?

    The independent progress signal the stall detector needs.  pip runs with
    --progress-bar off, so a large wheel prints one "Downloading..." line and
    then says nothing for the whole transfer AND the multi-minute extraction
    (79dcd068: the 2.5 GB CUDA torch wheel).  "No stdout" therefore cannot
    distinguish working from hung — but a working pip is always moving bytes.

    FAILS OPEN (returns True) when either sample is unavailable: psutil can
    lose the child to a permission error or a race with exit, and killing a
    healthy multi-GB install over a missing metric is worse than waiting.  The
    absolute wall-clock ceiling still bounds the run.  This is the OPPOSITE
    choice from scripts/_validate_verdict.py, which fails CLOSED — there,
    waving a bad build through ships it; here, a false kill destroys a good
    install.
    """
    if prev_io is None or cur_io is None:
        return True
    try:
        return (cur_io.read_bytes > prev_io.read_bytes
                or cur_io.write_bytes > prev_io.write_bytes)
    except AttributeError:
        return True


def _child_io_counters(pid):
    """Best-effort psutil io_counters() for `pid`; None when unavailable."""
    try:
        import psutil
        return psutil.Process(pid).io_counters()
    except Exception:
        # psutil missing, process already gone, or a platform without
        # io_counters — the caller treats None as "assume progress".
        return None


_CONSTRAINTS_FILENAME = 'hart-runtime-constraints.txt'


def _write_hart_constraints(dest_dir: str, requested=()) -> str | None:
    """Write a pip constraints file from hart-backend's OWN declared pins,
    and from what every distribution the app ships declares it needs.

    The second part (28 Nov 2026) is the same idea one step wider: see
    tts/_overlay_bundle.py.  ``requested`` is
    the names this install asks for by name: an install that asks for
    ``torch`` means to put its own build there, so neither bounds ON those
    names nor bounds declared BY the shipped copies of those names are
    written (the GPU torch install keeps resolving as it always did).

    WHY
    ───
    Runtime installs use ``--target``, and pip does NOT consider packages
    installed anywhere else when it resolves into a target directory.  So a
    TTS/STT dependency resolves its own requirements freely, and HARTOS's pins
    are simply not in the resolver's scope.  pip notices afterwards and says
    so — as a WARNING — then installs anyway:

        ctranslate2 4.8.1 -> "Successfully installed ... numpy-2.5.1"
        "hart-backend 0.0.0 requires numpy<2.0.0,>=1.25.0,
         but you have numpy 2.5.1 which is incompatible."

    Fourteen minutes later (2026-08-08 13:35) HARTOS Tier-1 died with
    ``cannot import name '_linalg' from partially initialized module
    numpy.linalg``, the real ``/chat`` route never registered, and the app
    served the boot-window stub "Loading tools... try again in a moment"
    indefinitely.  A user cannot recover from that, and hand-repairing
    ~/.nunba/site-packages is not a fix that ships.

    Feeding hart-backend's own ``Requires-Dist`` back to pip as CONSTRAINTS
    turns that warning into a refusal.  An install that now fails is one that
    would have bricked the backend, so failing is the correct outcome.

    The source of truth is the INSTALLED metadata — the same data pip already
    read to print the warning — so there is no second dependency list to drift
    from requirements.txt.

    FAIL-OPEN BY DESIGN: if the pins cannot be read this returns None and the
    install proceeds exactly as before.  A constraints *generator* must never
    be the reason an install cannot start; only a real conflict should stop it.
    """
    try:
        from importlib import metadata as _md
        reqs = _md.distribution('hart-backend').requires or []
    except Exception as exc:                       # not installed / no metadata
        logger.debug("constraints: hart-backend pins unreadable (%s)", exc)
        reqs = []

    lines = []
    for raw in reqs:
        req = (raw or '').strip()
        if not req:
            continue
        # pip rejects extras in a constraints file, and an environment marker
        # ("; extra == 'dev'") makes the entry conditional — neither belongs in
        # a floor we want applied unconditionally.
        if '[' in req or ';' in req:
            continue
        # No version bound means nothing to constrain; listing it would only
        # tell pip "this package may be installed", which it already knows.
        if not any(op in req for op in ('<', '>', '==', '~=', '!=')):
            continue
        lines.append(req)

    hart_count = len(lines)
    try:
        bundle_sp = _bundle_site()
        if bundle_sp:
            asked = {_dist_key(n) for n in requested}
            needs = _bundle_needs(bundle_sp, _site_dists(bundle_sp),
                                  skip_from=asked) or {}
            for target in sorted(needs):
                if target in asked:
                    continue
                for spec in sorted({s for s, _owner in needs[target]}):
                    line = f'{target}{spec}'
                    if line not in lines:
                        lines.append(line)
    except Exception as exc:                       # fail open, as above
        logger.warning("constraints: shipped needs unreadable (%s)", exc)
        del lines[hart_count:]

    if not lines:
        return None

    try:
        os.makedirs(dest_dir, exist_ok=True)
        path = os.path.join(dest_dir, _CONSTRAINTS_FILENAME)
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write("# Generated from the installed hart-backend metadata\n")
            fh.write("# and from what the shipped distributions declare.\n")
            fh.write("# Do not edit: rewritten on every runtime pip install.\n")
            fh.write("\n".join(lines) + "\n")
        logger.info("constraints: %d hart-backend pins + %d shipped needs "
                    "-> %s", hart_count, len(lines) - hart_count, path)
        return path
    except OSError as exc:
        logger.warning("constraints: could not write file (%s) — "
                       "install will proceed UNCONSTRAINED", exc)
        return None


# ─── The overlay may not break what the app ships ──────────────────────
# The rule, the sweep and their helpers live in tts/_overlay_bundle.py
# (stdlib only, so app.py can run the sweep before anything is imported
# from an overlay).  Here: where this app's bundle and overlays are, and
# what a pip install may ask for.

def _bundle_site() -> str | None:
    """The shipped site-packages of the running app; None outside a
    frozen build (a developer's tree is not a bundle)."""
    if not getattr(sys, 'frozen', False):
        return None
    return get_embed_site_packages()


def _pip_log_path(args: list) -> str:
    """The file a pip run of ``args`` is logged to (_run_pip), and the one
    the self-heal warning names.  A path only: _run_pip makes the folder.

    In the one log folder (HARTOS core.platform_paths), which keeps a source
    run under pytest off the owner's real folder (#384).  Named after the
    first package asked for, read by _requested_names: it skips every
    option's value (--constraint, --target, ...) and paths, and its name has
    no version range, so the file name is filesystem-safe.  Taking the first
    plain argument named the log after the --constraint file, which on
    Windows made 'pip_C:...' an alternate data stream on a 0-byte 'pip_C'
    file (#354).  'pip' when nothing was asked for by name."""
    from core.platform_paths import get_log_dir
    name = next(iter(_requested_names(args)), 'pip')
    return os.path.join(get_log_dir(), f'pip_{name}.log')


def _requested_names(args: list) -> list:
    """Distribution names a pip install was asked for by name."""
    names = []
    skip_next = False
    for a in args[1:]:
        if skip_next:
            skip_next = False
            continue
        if a.startswith('-'):
            # options that take a value in the next argument
            skip_next = a in ('--target', '-t', '--index-url', '-i',
                              '--extra-index-url', '--constraint', '-c',
                              '--requirement', '-r', '--find-links', '-f',
                              '--progress-bar', '--python-version',
                              '--platform', '--only-binary', '--no-binary')
            continue
        if os.path.sep in a or '/' in a or a.endswith(('.whl', '.txt')):
            continue
        m = re.match(r'[A-Za-z0-9][A-Za-z0-9._-]*', a)
        if m:
            names.append(m.group(0))
    return names


def _drop_specs_the_bundle_contradicts(args: list) -> list:
    """Take out requested specs whose version range excludes the copy the
    app ships.

    ``huggingface_hub>=0.27,<0.29`` asked for in the main interpreter of an
    app that ships 1.4.1 cannot be honoured: the shipped copy is what the
    app's own libraries need.  A bare name (``torch``) is not touched: it
    asks for the build an index serves (the GPU one), which is a hardware
    choice, not a downgrade.
    """
    bundle_sp = _bundle_site()
    tools = _packaging(bundle_sp) if bundle_sp else None
    if not bundle_sp or tools is None:
        return args
    Requirement, _SpecifierSet, Version = tools
    bundle = _site_dists(bundle_sp)
    kept = [args[0]]
    for a in args[1:]:
        try:
            req = Requirement(a) if not a.startswith('-') else None
        except Exception:
            req = None
        if req is not None and str(req.specifier):
            shipped = bundle.get(_dist_key(req.name))
            try:
                if shipped and len(shipped) == 1 and not req.specifier.contains(
                        Version(shipped[0][0]), prereleases=True):
                    logger.warning(
                        "install: '%s' left out: the app ships %s %s and its "
                        "own libraries need that copy", a, req.name,
                        shipped[0][0])
                    continue
            except Exception:
                pass
        kept.append(a)
    return kept


# The sweep app.py ran at start said its lines before logging was set up.
for _level, _line in _drain_sweep_report():
    logger.log(_level, _line)


def _verify_user_site_imports(success_line: str | None, args: list,
                              user_sp: str) -> tuple[bool, list[str]]:
    """Import-verify what this pip run claims to have put in user-site.

    Every install must restore what's broken — on an end user's machine
    nobody quarantines by hand.  2026-08-22 02:06: pip exited rc=2 on the
    hart-runtime-constraints install but printed a success line; the rescue
    branch below trusted it, and the ctranslate2 it left behind failed
    import ("partially initialized module"), shadowed the WORKING bundled
    copy (~/.nunba is deliberately first on sys.path), and killed every
    streaming STT request for 6.5 hours until a human moved the directory
    aside.  This function is that human, in code.

    For each package the run claims to have installed:
      * not present in user-site → nothing shadows, the bundle wins by
        absence — pass (pip also claimed numpy that run and never wrote
        the package dir).
      * present and imports in a clean subprocess → pass.
      * present but BROKEN:
          - a bundled counterpart exists → quarantine the user-site copy
            (dir + matching dist-info) to _quarantine_<name>_<stamp>/ so
            the bundled copy resolves again.  The system degrades to the
            working bundle; the failed install reports False so the heal
            loop may retry a clean reinstall.
          - no bundled counterpart → report False but LEAVE the directory:
            quarantining would remove the only copy, and pip overwrites
            it on the retry anyway.

    Returns (all_ok, [names that failed verification]).
    """
    if args and args[0] != 'install':
        return True, []

    # Package names, canonical source first: pip's own success line
    # ("Successfully installed name-1.2.3 other-name-0.4 ...").  Version
    # split is rsplit('-', 1): names may contain dashes, versions start at
    # the last dash (nvidia-cublas-cu12-12.9.2.10 → nvidia-cublas-cu12).
    names: list[str] = []
    if success_line and success_line.startswith('Successfully installed '):
        for tok in success_line[len('Successfully installed '):].split():
            names.append(tok.rsplit('-', 1)[0])
    elif not any(a in ('-r', '--requirement', '-c', '--constraint')
                 for a in args):
        # No success line (e.g. "already satisfied") — fall back to the
        # requested specs.  -r/-c installs carry file paths, not specs;
        # with no success line there is nothing verifiable there.
        for a in args[1:]:
            if a.startswith('-') or os.path.sep in a or a == user_sp:
                continue
            names.append(_canonical_import_name(a))

    # Verify the collateral set too, not only what pip claims: a run
    # that aborts on a locked .pyd tears packages it never named, and
    # a collateral tear is exactly the case nobody retries by name.
    names.extend(_COLLATERAL_CRITICAL)

    embed_sp = get_embed_site_packages() or ''
    python_exe = get_embed_python()
    failed: list[str] = []

    # The user site's entries as they are spelled on disk.  A distribution
    # named with capitals installs a lowercase package (MarkupSafe ->
    # markupsafe, Jinja2 -> jinja2, Pygments -> pygments).  On Windows the
    # existence check below matched it case-insensitively and the import
    # then ran as `import MarkupSafe`, which Python refuses although the
    # install is fine: live 2026-11-16 06:33 the crawl4ai setup (crawl4ai
    # 0.9.5 + playwright 1.65.2, pip rc 0) was reported failed and
    # markupsafe's dist-info quarantined.  The import uses the disk spelling.
    try:
        on_disk = {entry.lower(): entry for entry in os.listdir(user_sp)}
    except OSError:
        on_disk = {}

    for name in dict.fromkeys(names):          # keep order, drop dupes
        candidate = name.replace('-', '_')
        top = candidate.split('.')[0]          # filesystem unit for dotted names
        spelled = on_disk.get(top.lower())
        if spelled is None and (top.lower() + '.py') in on_disk:
            spelled = on_disk[top.lower() + '.py'][:-3]
        if spelled is not None and spelled != top:
            candidate = spelled + candidate[len(top):]
            top = spelled
        target_dir = os.path.join(user_sp, top)
        target_mod = os.path.join(user_sp, top + '.py')
        if not os.path.isdir(target_dir) and not os.path.isfile(target_mod):
            continue                            # nothing shadowing

        try:
            # python_exe is console-subsystem and Nunba.exe is GUI-subsystem, so
            # a naked spawn here paints a real console window -- and this runs
            # once PER PACKAGE NAME, so it is a burst of them, one at a time.
            # Same helper the three spawns above already use (:401, :578, :955);
            # the comment at :399 records that a naked spawn in this very file
            # was already found to cause "a repeating flash".
            from tts._subprocess import hidden_startupinfo
            _si, _cf = hidden_startupinfo()
            proc = subprocess.run(
                [python_exe, '-c',
                 f"import sys; sys.path.insert(0, {user_sp!r}); "
                 f"import {candidate}"],
                capture_output=True, text=True, timeout=120,
                env={**os.environ, 'PYTHONNOUSERSITE': '1'},
                startupinfo=_si, creationflags=_cf,
            )
            import_ok = proc.returncode == 0
            import_err = (proc.stdout + proc.stderr).strip()[-300:]
        except Exception as exc:                # timeout counts as broken
            import_ok = False
            import_err = f'{type(exc).__name__}: {exc}'
        if import_ok:
            continue

        failed.append(name)
        bundled = (embed_sp and (
            os.path.isdir(os.path.join(embed_sp, top))
            or os.path.isfile(os.path.join(embed_sp, top + '.py'))))
        if not bundled:
            logger.error(
                "install verify: %s landed in user-site but fails import "
                "(%s) and has NO bundled fallback — left in place for the "
                "heal loop to reinstall over", name, import_err)
            continue

        stamp = time.strftime('%Y%m%d-%H%M%S')
        qdir = os.path.join(user_sp, f'_quarantine_{top}_{stamp}')
        try:
            os.makedirs(qdir, exist_ok=True)
            moved = []
            for entry in os.listdir(user_sp):
                low = entry.lower()
                if entry == top or entry == top + '.py' or (
                        low.endswith('.dist-info')
                        and (low.startswith(top.lower() + '-')
                             or low.startswith(name.lower() + '-'))):
                    os.rename(os.path.join(user_sp, entry),
                              os.path.join(qdir, entry))
                    moved.append(entry)
            logger.error(
                "install verify: %s failed import (%s) — quarantined %s to "
                "%s so the bundled copy resolves again",
                name, import_err, moved, qdir)
        except OSError as exc:
            logger.error(
                "install verify: %s failed import AND quarantine failed "
                "(%s) — user-site copy still shadows the bundle", name, exc)

    return not failed, failed


def _run_pip(args: list[str], progress_cb: Callable | None = None,
             timeout: int = 900,
             stall_timeout: int = 120,
             heartbeat_s: int = 20) -> tuple[bool, str]:
    """Run pip with --target ~/.nunba/site-packages/ for user-writable installs.

    See _write_hart_constraints below for why every install carries
    `--constraint`.

    Streams pip stdout line-by-line, firing `progress_cb` with a status
    message every `heartbeat_s` seconds so the UI sees forward motion
    instead of a frozen "Step 1/2" card.

    Two independent deadlines:
      - `stall_timeout` (default 120s): aborts if pip produces NO output
        for that long. Catches stuck DNS, stuck mirrors, dead connection.
        Slow-downloading-but-progressing installs are not killed.
      - `timeout` (default 900s = 15 min): absolute wall-clock ceiling.
        Legitimate big installs (torch, parler_tts) can approach this
        on slow connections; short enough that a user never sees a card
        stuck for longer than the worst-case real install.

    Uses python-embed/python.exe -m pip but targets the user-writable
    ~/.nunba/site-packages/ directory instead of Program Files.
    """
    python_exe = get_embed_python()
    if not python_exe:
        return False, "python-embed not found"

    # Use --target for install commands so packages go to user-writable dir
    # instead of Program Files (which needs admin)
    user_sp = get_user_site_packages()
    if args and args[0] == 'install':
        # Refuse to let pip REWRITE a package this live process has
        # loaded: its .pyd is locked, pip dies partway, and every
        # package in the same run is left truncated (the 2026-08-25
        # tears).  Only explicitly-requested specs are checked — fresh
        # installs of absent packages stay allowed, and collateral
        # tears from constraint resolution are caught after the fact
        # by the widened verify + quarantine below.
        _live = []
        for _a in args[1:]:
            if _a.startswith('-') or os.path.sep in _a:
                continue
            _t = _canonical_import_name(_a).replace('-', '_').split('.')[0]
            if _t in sys.modules and (
                    os.path.isdir(os.path.join(user_sp, _t))
                    or os.path.isfile(os.path.join(user_sp, _t + '.py'))):
                _live.append(_t)
        if _live:
            logger.warning(
                "install deferred: %s are loaded in this process AND "
                "present in user-site — pip rewriting them would truncate "
                "(next boot's warmup installs before they load)", _live)
            return False, f"deferred: live modules {_live} in user-site"
        _asked_before = _requested_names(args)
        args = _drop_specs_the_bundle_contradicts(args)
        if _asked_before and not _requested_names(args):
            return True, ("nothing to install: the app already ships "
                          + ", ".join(_asked_before))
        _asked = _requested_names(args)
        args = args[:1] + [
            '--target', user_sp,
            '--no-build-isolation',  # Use system setuptools (pip's isolated build fails in frozen builds)
            '--progress-bar', 'off',  # Line-based output for streaming parse
        ] + args[1:]
        # Refuse, rather than warn, when a runtime install would break HARTOS.
        # `--target` makes pip resolve WITHOUT considering packages installed
        # elsewhere, so hart-backend's pins are invisible to the resolver.
        # Feeding them back as constraints is what turns the warning into a
        # refusal.  See _write_hart_constraints for the incident this fixes.
        _cfile = _write_hart_constraints(user_sp, _asked)
        if _cfile:
            args = args[:1] + ['--constraint', _cfile] + args[1:]

    cmd = [python_exe, '-m', 'pip'] + args
    env = os.environ.copy()
    env['PYTHONNOUSERSITE'] = '1'  # Don't leak to user site-packages
    # NOTE: do NOT set SETUPTOOLS_USE_DISTUTILS='stdlib'.  Python 3.12
    # removed `distutils` from the stdlib entirely; setuptools relies on
    # `_distutils_hack` to alias `distutils` -> `setuptools._distutils`.
    # Forcing 'stdlib' suppresses that hack -> `import distutils.core` in
    # setuptools.__init__.py raises ModuleNotFoundError -> pip's PEP 517
    # build subprocess crashes with `BackendUnavailable: Cannot import
    # 'setuptools.build_meta'` on every sdist (e.g. omegaconf 2.3.0 ->
    # antlr4-python3-runtime==4.9.3, which has no wheel on PyPI).  Was
    # added 2026-03-31 (zinc installer commit) on the assumption that
    # _distutils_hack was missing from python-embed; in practice
    # `_distutils_hack` is in ~/.nunba/site-packages from prior installs
    # AND/OR setuptools 82 bundles its own equivalent at
    # `setuptools/_distutils`.  Letting setuptools pick its own distutils
    # source works on Python 3.10/3.11/3.12 alike.  Regression guarded by
    # tests/test_package_installer.py::TestRunPipEnv.
    env['PYTHONUNBUFFERED'] = '1'  # Stream stdout immediately — no buffering

    logger.info(f"Running: {' '.join(cmd)}")
    if progress_cb:
        progress_cb(f"Running pip: {' '.join(args[:4])}...")

    import threading
    import time as _time

    try:
        from tts._subprocess import hidden_startupinfo
        si, cf = hidden_startupinfo()

        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, env=env,
            startupinfo=si, creationflags=cf,
        )

        # Shared state between the drain thread and the main body.
        state = {
            'last_line_t': _time.monotonic(),
            'last_beat_t': _time.monotonic(),
            'lines': [],
            'current_pkg': '',
        }
        # Baseline for the byte-movement progress signal (pip_made_progress).
        _prev_io = _child_io_counters(proc.pid)

        def _drain():
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.rstrip()
                if not line:
                    continue
                state['last_line_t'] = _time.monotonic()
                state['lines'].append(line)
                # Heuristic: pip "Collecting <pkg>" / "Downloading <file>"
                low = line.lower()
                if low.startswith('collecting '):
                    state['current_pkg'] = line.split(None, 1)[1].split('<')[0].strip()
                elif low.startswith('downloading '):
                    state['current_pkg'] = line
            proc.stdout.close()

        drain = threading.Thread(target=_drain, daemon=True, name='pip-drain')
        drain.start()

        t0 = _time.monotonic()
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            now = _time.monotonic()
            # Heartbeat: tell the UI something is still happening.
            #
            # This drives the UI ONLY.  It must never touch last_line_t:
            # heartbeat_s (20) < stall_timeout (120), so resetting the stall
            # clock here made `now - last_line_t` unable to ever reach the
            # threshold, and the proc.kill() below was UNREACHABLE for as long
            # as that line existed.  The heartbeat proves the PROCESS is alive
            # (poll() returned None); it says nothing about pip making
            # PROGRESS.  Two different facts — see pip_made_progress().
            if (now - state['last_beat_t']) >= heartbeat_s:
                pkg = state['current_pkg'] or 'packages'
                if progress_cb:
                    progress_cb(f"pip: {pkg} (elapsed {int(now - t0)}s)")
                state['last_beat_t'] = now

            # Real progress signal.  A large binary wheel (torch, parler_tts)
            # is silent on stdout during BOTH download and extraction
            # (79dcd068), but it is moving bytes the whole time.  Byte
            # movement — not the clock — is what keeps a healthy multi-minute
            # pull alive here, which preserves that fix for a real reason.
            _cur_io = _child_io_counters(proc.pid)
            if pip_made_progress(_prev_io, _cur_io):
                state['last_line_t'] = now
            _prev_io = _cur_io

            # Stall detection: no stdout line AND no bytes moved for
            # stall_timeout seconds.  Reachable again.
            if (now - state['last_line_t']) >= stall_timeout:
                proc.kill()
                drain.join(timeout=2)
                msg = (f"pip stalled — no output for {stall_timeout}s "
                       f"after '{state['current_pkg'] or 'startup'}'. "
                       f"Check network / mirror.")
                if progress_cb:
                    progress_cb(msg)
                return False, msg
            # Absolute wall-clock ceiling.
            if (now - t0) >= timeout:
                proc.kill()
                drain.join(timeout=2)
                msg = f"pip timed out after {timeout}s"
                if progress_cb:
                    progress_cb(msg)
                # Surface the timeout to the agent self-heal pipeline.
                # Pre-fix this returned False silently — no exception
                # raised → handle_exception never called → agent never
                # saw it.  Synthesize a TimeoutError (deterministic
                # fingerprint for the throttle dedup) and route via
                # error_advice so an autonomous fix path exists.
                try:
                    from core.error_advice import handle_exception
                    handle_exception(
                        TimeoutError(msg),
                        category='tts.install.pip_timeout',
                        severity='high',
                        agent_remediation=True,
                        context={
                            'timeout_s': timeout,
                            'last_pkg': state.get('current_pkg') or '',
                            'last_lines_tail': '\n'.join(
                                state.get('lines', [])[-10:]
                            ),
                            'remediation_hint': (
                                "pip install hit absolute wall-clock "
                                "ceiling.  Either the network is slow, "
                                "the index is unreachable, or a single "
                                "package (e.g. parler-tts pulling "
                                "transformers + torch) needs more time. "
                                "Bump timeout_s in the EngineSpec or "
                                "split the install plan into smaller "
                                "single-package passes (the "
                                "_self_heal_missing_transitives loop "
                                "already does this for transitives)."
                            ),
                        },
                    )
                except Exception:
                    pass
                return False, msg
            _time.sleep(0.5)

        drain.join(timeout=2)
        out = "\n".join(state['lines'])

        # Persist FULL pip output to a per-package log file so a
        # post-mortem (carets, full Python tracebacks, transitive
        # dep error chains) survives the logger's line-width truncation.
        # Without this, an rc!=0 pip run shows only the last ~800 chars
        # in gui_app.log — which often clips the actual error and shows
        # only the SyntaxError-indicator carets (`^^^^^^^...`), leaving
        # nothing actionable to debug from.  See Apr 2026 chatterbox
        # omegaconf rc=2 incident.
        try:
            _pip_log = _pip_log_path(args)
            os.makedirs(os.path.dirname(_pip_log), exist_ok=True)
            with open(_pip_log, 'w', encoding='utf-8') as _pf:
                _pf.write(f"# pip rc={rc}\n# cmd: {' '.join(cmd)}\n\n")
                _pf.write(out)
        except Exception:
            _pip_log = None

        # ENOSPC detection — disk full anywhere along the install
        # mid-flight.  Pip's exit code is rc=2 in this case but the
        # message is buried in the middle of the dep-resolver output;
        # surface a dedicated string the caller can branch on.
        out_low = out.lower()
        is_enospc = ('no space left' in out_low
                     or 'enospc' in out_low
                     or 'errno 28' in out_low
                     or '0x80070070' in out_low)  # Windows: not enough space

        # "Successfully installed <pkgs>" is pip's positive-result
        # line — when present it means the packages DID land on disk
        # even if pip exited rc!=0 due to a post-install dep-resolver
        # warning or build-system noise.  Without this rescue, a
        # successful install + a non-fatal rc=2 looks identical to the
        # caller, who then aborts the entire heal loop.  Captured
        # 2026-04-28 (chatterbox omegaconf: rc=2 from dep-conflict
        # warnings even though omegaconf landed on disk just fine).
        success_line = None
        for _line in state['lines']:
            if _line.startswith('Successfully installed '):
                success_line = _line
                break

        if rc == 0:
            # Even rc=0 can leave a torn package behind (interrupted write,
            # broken wheel) — and a torn package in user-site SHADOWS the
            # working bundled copy.  Verify before declaring victory.
            ok_verify, bad = _verify_user_site_imports(
                success_line, args, user_sp)
            # Ensure the target dir is on sys.path NOW (not just next restart)
            ensure_user_site_on_path()
            if ok_verify:
                return True, out
            logger.error(
                "pip rc=0 but %s failed import verification "
                "(quarantined where a bundled fallback exists; full log: %s)",
                bad, _pip_log or '(disabled)',
            )
            return False, out

        # rc != 0 below — but check if pip nonetheless reported
        # successful install of the target packages.  The success line is
        # a claim, not proof: verify it before trusting it (the 2026-08-22
        # rc=2 ctranslate2 install printed this line and was broken).
        if success_line and not is_enospc:
            ok_verify, bad = _verify_user_site_imports(
                success_line, args, user_sp)
            ensure_user_site_on_path()
            if ok_verify:
                logger.warning(
                    "pip exited rc=%d but reported success line: %s "
                    "(import-verified; treating as installed; full log: %s)",
                    rc, success_line, _pip_log or '(disabled)',
                )
                return True, out
            logger.error(
                "pip exited rc=%d with a success line, but %s failed import "
                "verification (quarantined where a bundled fallback exists; "
                "full log: %s)",
                rc, bad, _pip_log or '(disabled)',
            )
            return False, out

        # Honest failure — log the FULL output (not just last 800 chars)
        # via the per-package file path, plus the tail in the in-memory
        # log for the operator's first glance.
        _log_hint = f' (full output: {_pip_log})' if _pip_log else ''
        if is_enospc:
            logger.error(
                "pip failed (rc=%d, ENOSPC — disk full)%s. Tail:\n%s",
                rc, _log_hint, out[-1500:],
            )
        else:
            logger.error(
                "pip failed (rc=%d)%s. Tail:\n%s",
                rc, _log_hint, out[-1500:],
            )
        return False, out
    except Exception as e:
        return False, str(e)


# ── Which torch build this machine's GPU runs ─────────────────────────────────
#
# One choice, asked by the main interpreter's CUDA install
# (_install_gpu_torch_holding_lock) and by every voice venv's setup
# (tts.backend_venv.install_into_venv).  Candidates come from PyTorch's own
# index page for the package, never from a list of tags kept here: in Dec 2026
# torch 2.6.0 was on cu118-cu126, 2.14.1 on cu126-cu132 and 2.15.0 only on
# cu132/cu134, so any fixed list was already wrong for one voice.  The
# driver's CUDA level comes from HARTOS vram_manager.driver_cuda_level(),
# read only here, at install time; nvidia-smi is never run here for it.

#: PyTorch's wheel index: one page per package lists every build of it.
_PYTORCH_INDEX = 'https://download.pytorch.org/whl/'

_WHEEL_LINK_RE = re.compile(r'<a\s[^>]*?href="([^"]+)"[^>]*>([^<]+\.whl)</a>')
_CUDA_BUILD_RE = re.compile(r'cu(\d+)(\d)')
_ROCM_BUILD_RE = re.compile(r'rocm(\d+(?:\.\d+)*)')

#: The driver level taken when detect_gpu() reports a usable NVIDIA GPU but
#: its level cannot be read: cuda_available means the driver runs CUDA 12
#: (vram_manager's driver floor), so every 12.x build counts and no 13.x one.
_CUDA12_ANY = (12, float('inf'))


def _http(url: str, method: str = 'GET', byte_range: tuple | None = None,
          timeout: float = 60) -> tuple[dict, bytes]:
    """One HTTP request: (headers with lower-case names, body).  The one place
    the torch-build choice reaches the network."""
    import urllib.request
    from urllib.parse import urldefrag
    req = urllib.request.Request(urldefrag(url)[0], method=method)
    if byte_range is not None:
        req.add_header('Range', f'bytes={byte_range[0]}-{byte_range[1]}')
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if byte_range is not None and resp.status != 206:
            # A server that ignores the range would send the whole wheel.
            raise OSError(f"{url}: byte range not served (HTTP {resp.status})")
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return headers, (b'' if method == 'HEAD' else resp.read())


def _python_tag() -> str:
    """This interpreter's wheel tag ('cp312').  A backend venv has the same:
    core.venv_paths.venv_mismatch refuses one built by another major.minor."""
    return f'cp{sys.version_info[0]}{sys.version_info[1]}'


def _platform_tags() -> set:
    """The wheel platform tags this machine installs ({'win_amd64'})."""
    try:
        from packaging.tags import platform_tags
        return set(platform_tags())
    except Exception:
        import sysconfig
        return {sysconfig.get_platform().replace('-', '_').replace('.', '_')}


def _version_key(version: str) -> tuple:
    return tuple(int(p) if p.isdigit() else 0 for p in version.split('.'))


def torch_index_builds(package: str, version: str | None = None,
                       python_tag: str | None = None) -> dict:
    """``{build: wheel URL}`` of ``package`` on PyTorch's index page for it,
    for this Python tag and platform, e.g. {'cpu': ..., 'cu126': ...}.  With
    a version, only that version's builds; without one, each build's newest
    version.  The URL is the listed one, with the #sha256 pip checks."""
    from html import unescape
    from urllib.parse import urljoin
    page_url = f'{_PYTORCH_INDEX}{package}/'
    _headers, body = _http(page_url)
    tag = python_tag or _python_tag()
    platforms = _platform_tags()
    found = {}
    for href, name in _WHEEL_LINK_RE.findall(body.decode('utf-8', 'replace')):
        parts = unescape(name).strip()[:-len('.whl')].split('-')
        if len(parts) != 5:
            continue
        dist, ver, py, abi, plat = parts
        base, _sep, build = ver.partition('+')
        if dist != package or not build or (version and base != version):
            continue
        if py != tag or abi not in (tag, 'abi3', 'none'):
            continue
        if not set(plat.split('.')) & platforms:
            continue
        if build in found and _version_key(found[build][0]) >= _version_key(base):
            continue
        found[build] = (base, urljoin(page_url, unescape(href)))
    return {build: url for build, (_base, url) in found.items()}


def _cuda_level(text: str | None) -> tuple | None:
    """(major, minor) of a CUDA build tag ('cu126' -> (12, 6)) or of a driver
    level ('13.1' -> (13, 1)); None for anything else."""
    if not text:
        return None
    m = _CUDA_BUILD_RE.fullmatch(str(text))
    if m:
        return int(m.group(1)), int(m.group(2))
    parts = str(text).split('.')
    try:
        return int(parts[0]), (int(parts[1]) if len(parts) > 1 else 0)
    except ValueError:
        return None


def _gpu_kind() -> str | None:
    """'nvidia', 'amd' or None, from HARTOS vram_manager.detect_gpu(), the
    one GPU reading.  When HARTOS cannot be imported, the nvidia-smi name
    probe says whether an NVIDIA GPU is there."""
    try:
        from integrations.service_tools.vram_manager import vram_manager
        gpu = vram_manager.detect_gpu()
    except Exception:
        return 'nvidia' if has_nvidia_gpu() else None
    if gpu.get('cuda_available'):
        return 'nvidia'
    name = (gpu.get('name') or '').upper()
    if 'AMD' in name or 'RADEON' in name:
        return 'amd'
    return None


def _driver_cuda() -> tuple:
    """(major, minor) of the highest CUDA version the NVIDIA driver runs, from
    HARTOS vram_manager.driver_cuda_level(); _CUDA12_ANY when it cannot be
    read.  Asked only when a torch build is chosen, at install time: it costs
    an nvidia-smi run the GPU reading does not make."""
    try:
        from integrations.service_tools.vram_manager import driver_cuda_level
        return _cuda_level(driver_cuda_level()) or _CUDA12_ANY
    except Exception:
        return _CUDA12_ANY


def gpu_torch_builds(package: str = 'torch', version: str | None = None,
                     python_tag: str | None = None,
                     listed: dict | None = None) -> list:
    """The builds of ``package`` (==``version``; any version when None) that
    this machine's GPU runs, best first, as [(build, wheel URL)].  [] when
    there is no GPU or none is listed.

    NVIDIA: the CUDA builds at or below the driver's CUDA level, newest
    first; then the same major's newer minors, nearest first, as a last
    resort (NVIDIA's minor-version compatibility; the venv's CUDA check
    judges them).  A newer major is never offered.  AMD: the ROCm builds,
    newest first.  ``listed`` is torch_index_builds' answer when the caller
    already has it; otherwise the index is read here, and only when there is
    a GPU.
    """
    kind = _gpu_kind()
    if not kind:
        return []
    if listed is None:
        listed = torch_index_builds(package, version, python_tag)
    if kind == 'amd':
        rocm = [(_version_key(m.group(1)), b, u) for b, u in listed.items()
                if (m := _ROCM_BUILD_RE.fullmatch(b))]
        return [(b, u) for _k, b, u in sorted(rocm, reverse=True)]
    driver = _driver_cuda()
    cuda = [(lv, b, u) for b, u in listed.items()
            if b.startswith('cu') and (lv := _cuda_level(b))]
    at_or_below = sorted((c for c in cuda if c[0] <= driver), reverse=True)
    newer_minor = sorted(c for c in cuda if c[0] > driver and c[0][0] == driver[0])
    return [(b, u) for _lv, b, u in at_or_below + newer_minor]


class _RangedWheel(io.RawIOBase):
    """A wheel on the server read as a seekable file through HTTP range
    requests, so zipfile reads only its directory at the end."""

    def __init__(self, url: str, size: int):
        super().__init__()
        self._url, self._size, self._pos = url, size, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, offset, whence=io.SEEK_SET):
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self._size}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def read(self, n=-1):
        end = self._size if n is None or n < 0 else min(self._size, self._pos + n)
        if end <= self._pos:
            return b''
        _headers, body = _http(self._url, byte_range=(self._pos, end - 1))
        self._pos += len(body)
        return body


def wheel_sizes(url: str) -> tuple[int, int]:
    """(download bytes, installed bytes) of a wheel, without downloading it:
    Content-Length from one HEAD, and the sum of its files' sizes from the
    zip directory at its end, read by range requests.  PyTorch's index pages
    give no sizes."""
    import zipfile
    headers, _body = _http(url, method='HEAD')
    size = int(headers['content-length'])
    with zipfile.ZipFile(_RangedWheel(url, size)) as zf:
        return size, sum(info.file_size for info in zf.infolist())


def _bundled_torch_version() -> str | None:
    """The version of the torch python-embed bundles, without its local tag
    ('2.10.0'): from torch/version.py, else from the torch-<version>.dist-info
    folder's name, else from that folder's METADATA 'Version:' line.  The
    installed app keeps only the dist-info once a CUDA install removed
    python-embed's torch/ folder.  None when none of these is there."""
    import glob
    sp = get_embed_site_packages()
    if not sp:
        return None
    ver = _version_py(sp, 'torch')
    if not ver:
        for dist in sorted(glob.glob(os.path.join(sp, 'torch-*.dist-info'))):
            ver = os.path.basename(dist)[len('torch-'):-len('.dist-info')]
            if not ver[:1].isdigit():
                ver = None
                try:
                    with open(os.path.join(dist, 'METADATA'), encoding='utf-8',
                              errors='replace') as f:
                        for line in f:
                            if line.startswith('Version:'):
                                ver = line.split(':', 1)[1].strip()
                                break
                except OSError:
                    pass
            if ver:
                break
    return ver.split('+')[0] if ver else None


def install_gpu_torch(progress_cb: Callable | None = None) -> tuple[bool, str]:
    """Install GPU-accelerated PyTorch — detects GPU type centrally via vram_manager.

    The build comes from gpu_torch_builds, the one choice the voice venvs
    also ask: the CUDA (NVIDIA) or ROCm (AMD) build of the torch version
    python-embed bundles that this GPU runs.  No GPU returns False.

    ~2.5GB download. Only runs if current torch is +cpu variant.
    Uses a file-based lock so multiple Nunba boots don't stack
    concurrent 2.5GB downloads.
    """
    # Another process is installing the EXACT thing we want, so WAIT for it —
    # "someone else is already doing this" is not "this cannot be done".
    #
    # The docstring above says this lock exists so concurrent 2.5GB downloads do
    # not STACK. It was never a capability verdict. But main.py turned a held
    # lock into "using CPU TTS", which pinned the entire session to CPU one
    # second after a sibling install had started:
    #   13:13:34 CUDA ctranslate2 ready  ->  13:13:35 "using CPU TTS"
    #   17:09:06 CUDA ctranslate2 ready  ->  17:09:07 "using CPU TTS"
    # Every boot. The torch install then SUCCEEDED (~8 min, 496s of pip output)
    # and logged "will activate on next start" — but the session had already
    # downgraded. That is why TTS stopped being realtime while STT stayed on GPU.
    #
    # Waiting costs nothing user-visible: install_gpu_torch already runs off the
    # boot path. When the lock frees, the normal path resumes and short-circuits
    # immediately if torch is already the CUDA variant ("Only runs if current
    # torch is +cpu variant" above).
    _deadline = time.time() + _CUDA_TORCH_LOCK_WAIT_S
    while not _acquire_file_lock('cuda_torch'):
        if time.time() >= _deadline:
            # Still held after the wait. Report IN PROGRESS, not failure — the
            # caller must not read this as "no GPU available".
            return False, (INSTALL_IN_PROGRESS
                           + 'CUDA torch is being installed by another worker; '
                             'GPU TTS activates once it completes')
        time.sleep(5)
    # Every exit releases the lock.  Released only on the last line, the "No
    # GPU detected" / "already has GPU support" returns and any exception left
    # the lock naming this live process, so every later call in it waited the
    # full _CUDA_TORCH_LOCK_WAIT_S and then answered "in progress".
    try:
        return _install_gpu_torch_holding_lock(progress_cb)
    finally:
        _release_file_lock('cuda_torch')


def _install_gpu_torch_holding_lock(progress_cb: Callable | None) -> tuple[bool, str]:
    """The install itself; install_gpu_torch holds the 'cuda_torch' lock
    around it and releases it on every exit."""
    # Central GPU detection — one source of truth
    gpu_type = _gpu_kind()

    if not gpu_type:
        return False, "No GPU detected"

    variant = get_torch_variant()
    if variant not in ('cpu', 'unknown', 'none'):
        return True, f"torch already has GPU support ({variant})"

    label = 'ROCm' if gpu_type == 'amd' else 'CUDA'
    if progress_cb:
        progress_cb(f"Installing {label} PyTorch (~2.5GB download)...")

    # Don't uninstall CPU torch from python-embed (read-only Program Files).
    # Just install GPU torch to ~/.nunba/site-packages/ — it shadows the
    # CPU stub on sys.path (app.py inserts user site at index 0).

    # Install GPU torch: the build of the bundled torch version that this GPU
    # runs, from the one shared choice (gpu_torch_builds).  When that version
    # cannot be read, or none of its builds runs here, the newest build the
    # driver runs, unpinned, as the fixed cu124 index used to give.
    _version = _bundled_torch_version()
    try:
        _builds = gpu_torch_builds('torch', _version)
        if not _builds and _version:
            logger.info("CUDA torch: no %s build of torch %s for this GPU is "
                        "listed; taking the newest build the driver runs",
                        label, _version)
            _version = None
            _builds = gpu_torch_builds('torch')
    except Exception as exc:
        return False, f"PyTorch's wheel index could not be read: {exc}"
    if not _builds:
        return False, f"No {label} build of torch for this GPU is listed"
    _torch_index = _PYTORCH_INDEX + _builds[0][0]
    _torch_spec = f'torch=={_version}' if _version else 'torch'
    _target = get_user_site_packages()
    # timeout=3600 / stall_timeout=1800: pip emits ONE "Downloading..." line
    # then goes silent for the whole 2.5 GB transfer, so the default 120s stall
    # killer fires mid-download every time on a slow link. 1800s gives runway for
    # the full wheel; the 3600s hard timeout still kills a genuinely hung pip.
    ok, msg = _run_pip([
        'install', _torch_spec, 'torchaudio',
        '--index-url', _torch_index,
    ], progress_cb, timeout=3600, stall_timeout=1800)

    # Fallback: if C: is full (ENOSPC), retry to D: drive.
    # CUDA torch is 2.5GB — C: often has <5GB free on 500GB disks
    # that are full with system files + models.
    # The D: folder is made private first (tts._private_dir): at a drive root
    # every authenticated user could otherwise write into it, and workers load
    # from it.  A folder that cannot be made private is not used.
    if not ok and 'No space left' in msg and not _make_private_d_drive_site():
        logger.warning("CUDA torch: C: is full, and the D: drive site could "
                       "not be made private to this user; not installing "
                       "there (%s)", _D_DRIVE_ROOT)
    elif not ok and 'No space left' in msg:
        _d_target = os.path.join(_D_DRIVE_ROOT, 'site-packages')
        if progress_cb:
            progress_cb("C: drive full — installing CUDA torch to D: drive...")
        logger.info("CUDA torch: C: ENOSPC, retrying to D: drive")
        ok, msg = _run_pip([
            'install', _torch_spec, 'torchaudio',
            '--index-url', _torch_index,
            '--target', _d_target, '--no-deps',
        ], progress_cb, timeout=3600, stall_timeout=1800)
        if ok:
            _target = _d_target
            logger.info("CUDA torch installed to D: drive successfully")

    if ok:
        # Remove ANY torch from python-embed so the CUDA version from
        # ~/.nunba/site-packages is the one and only torch on sys.path.
        #
        # Was previously gated on `version == '0.0.0'` (stub-only) — but
        # cx_Freeze bundles the dev .venv's REAL torch (e.g. v2.10.0+cpu)
        # into python-embed at build time, NOT a 0.0.0 stub.  The check
        # never fired, both real torches stayed on sys.path, and Python
        # tripped the partial-init / circular-import detector when one
        # torch's __init__.py finished while a transitive resolved a
        # submodule from the other version.  Validate.log symptom:
        #   AttributeError: partially initialized module 'torch'
        #   has no attribute 'autograd' (most likely due to a circular
        #   import)
        # cascading across helper, autogen, create_recipe, reuse_recipe,
        # gather_agentdetails, lifecycle_hooks → SKIPped the deep
        # health check → masked Tier-1 failure for weeks.
        #
        # When we reach this branch, install_gpu_torch() returned True,
        # meaning the CUDA torch is verifiably installed in ~/.nunba.
        # That makes ~/.nunba canonical — python-embed's torch is stale
        # by definition and MUST go.  For users without GPU,
        # install_gpu_torch never runs, so this branch is skipped and
        # python-embed/torch stays as the only torch.
        _embed_sp = get_embed_site_packages()
        if _embed_sp:
            import shutil
            for _stub_dir in ('torch', 'torchaudio'):
                _stub_path = os.path.join(_embed_sp, _stub_dir)
                if os.path.isdir(_stub_path):
                    try:
                        shutil.rmtree(_stub_path, ignore_errors=True)
                        logger.info(
                            f"Removed bundled {_stub_dir} from python-embed "
                            f"(CUDA torch in ~/.nunba is canonical)")
                    except Exception as _e:
                        logger.debug(f"Could not remove {_stub_dir}: {_e}")

        # Fix torch/_C directory conflict in CUDA install target too
        # pip creates both _C.cpXYZ.pyd (the real extension) AND _C/ (stubs).
        # The directory shadows the .pyd → "Failed to load PyTorch C extensions"
        _user_sp = get_user_site_packages()
        _torch_c_dir = os.path.join(_user_sp, 'torch', '_C')
        if os.path.isdir(_torch_c_dir):
            import shutil
            shutil.rmtree(_torch_c_dir, ignore_errors=True)
            logger.info("Removed torch/_C directory conflict from user site-packages")
        _torch_c_fb = os.path.join(_user_sp, 'torch', '_C_flatbuffer')
        if os.path.isdir(_torch_c_fb):
            shutil.rmtree(_torch_c_fb, ignore_errors=True)

        # Make the new torch the one this session imports.
        _activate_installed_torch(progress_cb)
    return ok, msg


def _activate_installed_torch(progress_cb: Callable | None) -> None:
    """Make the torch just installed in ~/.nunba/site-packages the one this
    process imports: the user site goes first on sys.path, its torch/lib
    joins the DLL search path on Windows, the import caches are cleared, and
    every torch module is dropped from sys.modules and torch imported again.

    Its own step so a test that fakes a successful pip can leave it out.  Run
    there, it imported whatever real torch was on the path a second time over
    the torch._C already loaded ("function '_has_torch_function' already has
    a docstring"), swallowed that, and left torch._C without torch for the
    rest of the run: the 19 macOS setup errors in test_gpu_path_synthetic.
    """
    _user_sp = get_user_site_packages()

    # Ensure user site-packages is on sys.path BEFORE python-embed
    ensure_user_site_on_path()

    # Add torch/lib to DLL search path (Windows — needed for CUDA DLLs)
    _torch_lib = os.path.join(_user_sp, 'torch', 'lib')
    if os.path.isdir(_torch_lib) and sys.platform == 'win32':
        try:
            os.add_dll_directory(_torch_lib)
        except Exception:
            pass
        os.environ['PATH'] = _torch_lib + os.pathsep + os.environ.get('PATH', '')

    # Invalidate cached import checks
    _invalidate_import_cache()

    # Force-reload torch in current session
    _torch_mods = [k for k in sys.modules if k == 'torch' or k.startswith('torch.')]
    for k in _torch_mods:
        del sys.modules[k]
    try:
        import torch
        if torch.cuda.is_available():
            logger.info(f"CUDA torch active in current session: {torch.cuda.get_device_name(0)}")
            if progress_cb:
                progress_cb(f"CUDA PyTorch ready — {torch.cuda.get_device_name(0)}")
        else:
            logger.warning("CUDA torch installed but not available in current session (may need restart)")
            if progress_cb:
                progress_cb("CUDA PyTorch installed — will activate on next start")
    except Exception as e:
        logger.warning(f"torch reload after CUDA install failed: {e}")
        if progress_cb:
            progress_cb("CUDA PyTorch installed — will activate on next start")


# ── A CUDA ctranslate2 install that failed is not retried every boot ──────────
#
# main.py's TTS warmup runs on every boot, and it (like llama_installer's
# first-run path) installed the runtime whenever it was missing.  On a box
# where it can never install (offline, pip failure, CUDA major mismatch, full
# disk) that re-ran pip for nvidia-cublas / cudnn on every boot and failed
# each time.  A failed install is recorded here, with its reason and what was
# installed when it failed; the automatic callers ask
# should_install_gpu_ctranslate2() and skip while nothing has changed, for at
# most _CT2_FAILURE_TTL_S.  The first skip after a failure says so on a card,
# once for that failure.  The setup wizard (desktop/ai_installer.py) calls
# install_gpu_ctranslate2 directly and always retries.
#
# Every attempt that ran pip and failed is recorded, whatever the reason:
# offline or an unreachable index (an air-gapped box ran pip on every boot),
# a stall or timeout (900 s each), a refusal by HARTOS's own pins (decided by
# this build, which the marker is keyed on), a missing wheel, a full disk.
# The 24 h expiry bounds how long a temporary one keeps GPU speech off; a new
# build or worker interpreter retries at once.  Only an attempt that never
# ran pip ('deferred:', python-embed missing) is not recorded.

#: How long a recorded failure keeps the boot from retrying.
_CT2_FAILURE_TTL_S = 24 * 3600

# _run_pip's words for an attempt that did not get to run pip at all.
_CT2_NOT_RUN_PREFIXES = ('deferred:', 'python-embed not found')

#: A 'GPU speech is off' card shown in this process (never twice in a boot,
#: even when the marker cannot record that it was shown).
_ct2_card_shown = False


def _ct2_failure_is_recordable(msg: str) -> bool:
    """True when pip ran and failed; False when it never ran."""
    return not (msg or '').startswith(_CT2_NOT_RUN_PREFIXES)


def install_did_not_run(msg) -> bool:
    """True when an install's answer means nothing was tried, so it is not a
    failure to remember: another install holds the lock (INSTALL_IN_PROGRESS)
    or pip never got to run (_CT2_NOT_RUN_PREFIXES; install_backend_full
    passes those on inside its own words, "Failed to install x: deferred:
    ...", so they are looked for anywhere in the answer)."""
    text = str(msg or '')
    return text.startswith(INSTALL_IN_PROGRESS) or any(
        p in text for p in _CT2_NOT_RUN_PREFIXES)


def _ct2_failure_marker_path() -> str:
    return os.path.join(_INSTALL_LOCK_DIR, 'cuda_ctranslate2_failed.json')


def _installed_build_id() -> str:
    """What is installed, for "has anything changed since the failure":
    a hash of the frozen build's BUILD_INFO.txt (scripts/build.py writes one
    per build, beside the exe), or 'source' when there is none."""
    import hashlib
    if getattr(sys, 'frozen', False):
        info = os.path.join(os.path.dirname(os.path.abspath(sys.executable)),
                            'BUILD_INFO.txt')
        try:
            with open(info, 'rb') as fh:
                return 'build:' + hashlib.sha256(fh.read()).hexdigest()[:16]
        except OSError as exc:
            logger.debug("CUDA ctranslate2 marker: no BUILD_INFO.txt (%s)", exc)
    return 'source'


def _ct2_install_context() -> dict:
    """The build and the worker interpreter the install targets: when either
    changes, a recorded failure no longer stands."""
    try:
        from core.venv_paths import venv_creator_python
        python_exe = venv_creator_python() or ''
    except Exception as exc:  # noqa: BLE001 -- best-effort context
        logger.debug("CUDA ctranslate2 marker: no worker python (%s)", exc)
        python_exe = ''
    return {'build': _installed_build_id(), 'python': python_exe}


def _record_ct2_install_failure(reason: str) -> None:
    """Write the failure marker: why, when, and the context it failed in."""
    import json
    tail = [ln.strip() for ln in (reason or '').splitlines() if ln.strip()]
    now = time.time()
    record = {
        'reason': (tail[-1] if tail else 'unknown')[:300],
        'at': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now)),
        'at_epoch': now,
        **_ct2_install_context(),
    }
    path = _ct2_failure_marker_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(record, fh)
    except OSError as exc:
        logger.warning("CUDA ctranslate2: could not record the failed install "
                       "(%s); the next boot will try again", exc)


def _clear_ct2_install_failure() -> None:
    try:
        os.remove(_ct2_failure_marker_path())
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("CUDA ctranslate2: could not clear the failure marker "
                       "%s (%s)", _ct2_failure_marker_path(), exc)


def _ct2_failure_that_still_stands() -> dict | None:
    """The recorded failure when it was recorded for what is installed now,
    less than _CT2_FAILURE_TTL_S ago, else None.  An unreadable marker, or one
    without a time (written before the expiry existed), does not block."""
    import json
    path = _ct2_failure_marker_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding='utf-8') as fh:
            record = json.load(fh)
    except (OSError, ValueError) as exc:
        logger.warning("CUDA ctranslate2: failure marker %s unreadable (%s); "
                       "ignoring it", path, exc)
        return None
    now = _ct2_install_context()
    if any(record.get(k) != v for k, v in now.items()):
        logger.info("CUDA ctranslate2: the install failed before on another "
                    "build or interpreter; trying again")
        return None
    at = record.get('at_epoch')
    if not isinstance(at, (int, float)) or time.time() - at >= _CT2_FAILURE_TTL_S:
        logger.info("CUDA ctranslate2: the recorded failure is over %d h old; "
                    "trying again", _CT2_FAILURE_TTL_S // 3600)
        return None
    return record


def _ct2_hours_until_retry(prior: dict) -> int:
    """Whole hours (at least 1) until the recorded failure expires."""
    import math
    left = _CT2_FAILURE_TTL_S - (time.time() - float(prior.get('at_epoch', 0)))
    return max(1, math.ceil(left / 3600))


def _ct2_off_card_message(prior: dict) -> str:
    """What the skipped boot tells the owner.  It says 'failed', which is what
    makes the setup card render as finished rather than as a spinner, and it
    names only what will really happen: nothing in the app retries this on
    demand (--setup-ai exits "already configured"; the web UI has no entry),
    and the gate runs only at a start (main.py's warm-up, the first-run
    installer), so a Nunba that stays up does not retry: the card says the
    retry comes at the next start once the record has expired."""
    return (f"GPU speech is off: the GPU speech runtime install failed "
            f"({prior.get('reason', 'unknown reason')}). It will be tried "
            f"again at the next start, after about "
            f"{_ct2_hours_until_retry(prior)} h.")


def _announce_ct2_off(prior: dict) -> None:
    """Show the skipped boot as a setup card (the cuda_ctranslate2 job the
    install itself reports on), once per recorded failure: the marker keeps
    'announced', and a process never shows it twice even if that write
    fails."""
    global _ct2_card_shown
    if _ct2_card_shown or prior.get('announced'):
        return
    _ct2_card_shown = True
    try:
        from integrations.social.realtime import publish_event
        publish_event('setup_progress', {
            'type': 'setup_progress',
            'job_type': 'cuda_ctranslate2',
            'status': 'error',
            'complete': True,
            'message': _ct2_off_card_message(prior),
        })
    except Exception as exc:  # noqa: BLE001 -- the card is best-effort
        logger.warning("CUDA ctranslate2: could not show the 'GPU speech is "
                       "off' card (%s: %s)", type(exc).__name__, exc)
        return
    try:
        from core.file_cache import atomic_json_write
        atomic_json_write(_ct2_failure_marker_path(),
                          {**prior, 'announced': True}, indent=None)
    except Exception as exc:  # noqa: BLE001 -- the card was shown
        logger.warning("CUDA ctranslate2: could not record that the card was "
                       "shown (%s); a later boot may show it again", exc)


def _ct2_retry_wording(prior: dict) -> str:
    """When a skipped install is tried again: at a start, since only the
    boot warm-up and the first-run installer ask the gate.  A source run has
    no build to update, so it does not promise one."""
    after = f"at the next start after about {_ct2_hours_until_retry(prior)} h"
    if _installed_build_id() == 'source':
        return after
    return f"{after}, or at once after an update"


def should_install_gpu_ctranslate2() -> bool:
    """The boot-time gate for ``install_gpu_ctranslate2``: an NVIDIA GPU, the
    runtime not usable (``is_cuda_ctranslate2``), and no failed install
    recorded for what is installed now.  A recorded failure is skipped with a
    WARNING naming its reason and a "GPU speech is off" card; it is retried
    after _CT2_FAILURE_TTL_S, after an update, when the worker interpreter
    changes, or when the owner runs AI setup.  Never raises."""
    try:
        if not has_nvidia_gpu():
            return False
        if is_cuda_ctranslate2():
            _clear_ct2_install_failure()
            return False
        prior = _ct2_failure_that_still_stands()
        if prior:
            logger.warning(
                "CUDA ctranslate2 not installed this boot: the install failed "
                "at %s (%s); speech-to-text stays on CPU. It is tried again %s "
                "(marker: %s)",
                prior.get('at', '?'), prior.get('reason', '?'),
                _ct2_retry_wording(prior), _ct2_failure_marker_path())
            _announce_ct2_off(prior)
            return False
        return True
    except Exception as exc:  # noqa: BLE001 -- a boot gate must not crash boot
        logger.warning("CUDA ctranslate2 gate failed (%s: %s); not installing "
                       "this boot", type(exc).__name__, exc)
        return False


def install_gpu_ctranslate2(progress_cb: Callable | None = None) -> tuple[bool, str]:
    """Install the CUDA runtime deps faster-whisper needs to run STT on GPU.

    faster-whisper runs on CTranslate2, NOT torch — so a CUDA-enabled torch
    is neither necessary nor sufficient for GPU whisper.  CTranslate2 needs
    the NVIDIA cuBLAS + cuDNN runtime libraries at decode time, and the
    PyPI wheel does not ship cuBLAS, so without them STT falls back to CPU
    int8 even on an RTX card.  ``is_cuda_ctranslate2`` is the check for
    exactly that.

    This installs the missing runtime, into the SAME user-writable
    ``~/.nunba/site-packages/`` target that ``install_gpu_torch`` uses,
    reusing the same ``_run_pip`` (``--target`` + timeout + lock) plumbing:
      - ``ctranslate2``        (upgraded — the CPU wheel stays, but a
                                current build is needed for cuBLAS-12/cuDNN-9)
      - ``nvidia-cublas-cu12``
      - ``nvidia-cudnn-cu12==9.*`` (CTranslate2 4.x links cuDNN 9)

    Best-effort by contract: NVIDIA-only, never raises, never blocks
    boot.  On a CPU-only box it no-ops with a debug log.  Mirrors
    ``install_gpu_torch``: same file-lock, same GPU detection
    (vram_manager first, ``has_nvidia_gpu`` fallback), same
    ``ensure_user_site_on_path`` + cache invalidation.  The DLL dirs are
    wired by python-embed's startup hook in every worker it starts, so the
    next worker spawn (this session or the next) finds cuBLAS / cuDNN.
    """
    if not _acquire_file_lock('cuda_ctranslate2'):
        return False, "Another process is already installing CUDA ctranslate2"

    # Central GPU detection — one source of truth, same as install_gpu_torch.
    # ctranslate2 CUDA is NVIDIA-only (no ROCm build), so AMD is a no-op too.
    try:
        from integrations.service_tools.vram_manager import vram_manager
        gpu = vram_manager.detect_gpu()
        is_nvidia = bool(gpu.get('cuda_available'))
    except Exception:
        is_nvidia = has_nvidia_gpu()

    if not is_nvidia:
        _release_file_lock('cuda_ctranslate2')
        logger.debug(
            "install_gpu_ctranslate2: no NVIDIA GPU — STT stays on CPU int8 "
            "(no-op)")
        return False, "No NVIDIA GPU detected"

    if progress_cb:
        progress_cb("Installing CUDA runtime for GPU speech-to-text "
                    "(ctranslate2 + cuBLAS/cuDNN)...")

    # Same _run_pip plumbing as install_gpu_torch: --target ~/.nunba/
    # site-packages, --no-build-isolation, streaming + stall/wall-clock
    # timeouts, file-lock-coordinated.  No parallel pip-target code.
    # ``-U`` so an existing CPU-only ctranslate2 is upgraded in place to
    # a build that links cuBLAS-12 / cuDNN-9 rather than being skipped.
    ok, msg = _run_pip([
        'install', '-U',
        'ctranslate2',
        'nvidia-cublas-cu12',
        'nvidia-cudnn-cu12==9.*',
    ], progress_cb, timeout=900)

    if ok:
        # The runtime is used by the STT worker, a python-embed child, never
        # by this process; python-embed's startup hook
        # (scripts/rebuild_python_embed.SITECUSTOMIZE_SOURCE) puts
        # nvidia/{cublas,cudnn}/bin on each child's DLL search path, so the
        # next worker (and is_cuda_ctranslate2's probe) reaches them.
        ensure_user_site_on_path()

        # Invalidate cached import checks so a re-probe sees the new libs.
        _invalidate_import_cache()
        _clear_ct2_install_failure()
        logger.info(
            "CUDA ctranslate2 runtime installed — faster-whisper will load "
            "on GPU once the CTranslate2 CUDA probe re-runs (next STT load "
            "or restart)")
        if progress_cb:
            progress_cb("GPU speech-to-text runtime ready — Whisper will use "
                        "the GPU")
    else:
        logger.warning("CUDA ctranslate2 install failed (STT stays on CPU): %s",
                       msg)
        # Every attempt that ran pip is recorded against this build; the 24 h
        # expiry bounds a temporary one (see _ct2_failure_is_recordable).
        if _ct2_failure_is_recordable(msg):
            _record_ct2_install_failure(msg)
        else:
            logger.info("CUDA ctranslate2: pip did not run (%s); nothing "
                        "recorded, the next boot tries again", msg[:80])

    _release_file_lock('cuda_ctranslate2')
    return ok, msg


def install_backend_packages(backend: str,
                              progress_cb: Callable | None = None) -> tuple[bool, str]:
    """Install pip packages required for a TTS backend.

    Returns (success, message).
    """
    packages = BACKEND_PACKAGES.get(backend, [])
    if not packages:
        # An engine that installs into its own venv has an empty main
        # plan by design; reaching here means its venv plan was not
        # found, so nothing would be installed.  That is a failure to
        # report, not "nothing needed" (F5 read as installed for weeks).
        if get_install_target(backend) == 'venv':
            return False, (f"{backend} installs into its own environment, "
                           f"but no install plan was found for it, so "
                           f"nothing was installed. Give that engine a "
                           f"pip_install_plan in the HARTOS engine registry")
        return True, f"No packages needed for {backend}"

    # Check what's already installed.  Pip specs like `parler-tts==0.2.2`
    # carry a version clause; `_canonical_import_name` strips it before
    # the import-name lookup — otherwise `importlib.util.find_spec(
    # 'parler_tts==0.2.2')` raises ModuleNotFoundError (J67 red-product).
    to_install = []
    for pkg in packages:
        if not is_package_installed(_canonical_import_name(pkg)):
            to_install.append(pkg)

    display_name = BACKEND_DISPLAY_NAMES.get(backend, backend)

    # CUDA torch gate — runs BEFORE the "all packages installed" early
    # return.  Previously this check was gated by 'torchaudio in
    # to_install', but torchaudio's .py files often pre-exist in
    # python-embed/ so find_spec() reports True and torchaudio is NOT
    # in to_install — even when CUDA torch is entirely missing.  That
    # turned "all packages reported installed" into a false positive
    # for GPU backends and CUDA torch upgrade never ran on a fresh
    # machine.  Now we ask is_cuda_torch() directly — single source of
    # truth for "is CUDA torch present?" — and the check runs before
    # the to_install short-circuit.
    needs_gpu = backend not in ('piper',)
    cuda_torch_was_installed = False
    if needs_gpu and has_nvidia_gpu() and not is_cuda_torch():
        if progress_cb:
            progress_cb("GPU detected but CUDA torch missing — installing CUDA torch first (~2.5GB)...")
        cuda_ok, cuda_msg = install_gpu_torch(progress_cb)
        if cuda_ok:
            cuda_torch_was_installed = True
            # install_gpu_torch installs torch + torchaudio together
            to_install = [p for p in to_install if p != 'torchaudio']
        else:
            logger.warning(f"CUDA torch install failed: {cuda_msg}")
            # Continue — caller decides how to handle a still-CPU torch.

    if not to_install and not cuda_torch_was_installed:
        # Pip-level "all installed" is an unreliable success signal —
        # is_package_installed only checks top-level find_spec, missing
        # transitives the upstream package omits from install_requires
        # (chatterbox-tts pulled this stunt twice: librosa, then perth).
        # Run the deep self-heal probe BEFORE returning so we either
        # confirm the engine is truly runnable or auto-install the
        # actual missing transitive.  Skipping this check is what
        # caused the perth failure on a chatterbox re-install where
        # librosa was already on disk from the prior heal attempt.
        deep_ok, healed = _self_heal_missing_transitives(
            backend, progress_cb=progress_cb,
        )
        if healed:
            logger.info(
                f"Self-heal (early-return path) installed transitives for "
                f"{backend}: {healed} — add to HARTOS pip_install_plan"
            )
        if deep_ok:
            return True, f"All packages for {backend} already installed"
        # Deep probe failed even after self-heal — fall through to the
        # error_advice handoff at the bottom of the function so an
        # autogen agent can investigate.
        all_ok = False
        # Skip the redundant top-level verify since to_install is empty
        # — go straight to the agent-remediation path below.
        try:
            from core.error_advice import handle_exception
            handle_exception(
                RuntimeError(
                    f"deterministic self-heal exhausted for {backend} "
                    f"(early-return path) after installing {healed}"
                ),
                category='tts.install.self_heal_exhausted',
                severity='high',
                agent_remediation=True,
                context={
                    'backend': backend,
                    'display_name': display_name,
                    'attempted_packages': packages,
                    'healed_during_loop': healed,
                    'path': 'early-return (all-pip-installed)',
                    # Single source of truth for the probe-err path —
                    # was inline `os.path.join(..., 'probe_{backend}.err')`
                    # repeated 3x in this file before consolidation.
                    'probe_err_file': probe_err_path(backend),
                },
            )
        except Exception:
            pass
        return False, f"Deep probe failed for {backend} after self-heal"

    if to_install and progress_cb:
        progress_cb(f"Installing packages for {display_name}: {', '.join(to_install)}")

    # torchaudio install for the case where CUDA torch was already
    # present (or no GPU) but torchaudio itself is genuinely missing.
    if needs_gpu and 'torchaudio' in to_install:
        variant = get_torch_variant()
        if variant == 'cpu':
            idx_url = 'https://download.pytorch.org/whl/cpu'
        else:
            idx_url = f'https://download.pytorch.org/whl/{variant}'
        ok, msg = _run_pip([
            'install', 'torchaudio', '--index-url', idx_url,
        ], progress_cb)
        if ok:
            to_install = [p for p in to_install if p != 'torchaudio']

    # Install remaining packages
    if to_install:
        ok, msg = _run_pip(['install'] + to_install, progress_cb)
        if not ok:
            return False, f"Failed to install {to_install}: {msg}"

    # Invalidate import cache so _can_run_backend() re-checks
    _invalidate_import_cache()

    # Verify installation.  Use `_canonical_import_name` so a spec like
    # `huggingface_hub>=0.27.0,<0.29.0` is stripped to `huggingface_hub`
    # before `find_spec` — otherwise `find_spec('huggingface_hub>=0')`
    # raises ModuleNotFoundError, masking a successful install and
    # producing an empty-500 to the caller (J67 red-product).
    all_ok = True
    for pkg in packages:
        import_name = _canonical_import_name(pkg)
        if not is_package_installed(import_name):
            all_ok = False
            logger.warning(f"Package {pkg} ({import_name}) not importable after install")

    # Deep self-heal probe — runs the SAME subprocess import that
    # _torch_probe uses at runtime, so a chatterbox-style failure
    # (top-level `import chatterbox` succeeds → `from .tts import
    # ChatterboxTTS` blows up on missing `import librosa` because the
    # upstream package omits it from install_requires) gets caught
    # HERE, on the install screen, instead of 5 minutes later when the
    # user actually tries to talk and verified_synth reports
    # "synthesize returned no path" with no recovery path.
    #
    # If the deep probe surfaces a ModuleNotFoundError for an
    # un-declared transitive, install it + retry.  Bounded so a
    # genuinely broken upstream doesn't loop forever — when the loop
    # gives up (3 iterations or non-ModuleNotFound failure mode), the
    # central error_advice handler files an AgentGoal so an autogen
    # agent can take over investigation (alternate package versions,
    # upstream-issue search, alternate engines).
    if all_ok:
        deep_ok, healed = _self_heal_missing_transitives(
            backend, progress_cb=progress_cb,
        )
        if healed:
            logger.info(
                f"Self-heal installed transitive deps for {backend}: {healed} "
                f"— add these to HARTOS pip_install_plan to skip this loop next time"
            )
        if not deep_ok:
            all_ok = False
            # Hand off to the central error advice fan-out so an
            # autogen agent can investigate beyond the deterministic
            # loop.  Uses the existing crash_reporter (Sentry capture)
            # + GoalManager.create_goal pipeline; no parallel paths.
            try:
                from core.error_advice import handle_exception
                handle_exception(
                    RuntimeError(
                        f"deterministic self-heal exhausted for {backend} "
                        f"after installing {healed}; deep probe still fails"
                    ),
                    category='tts.install.self_heal_exhausted',
                    severity='high',
                    agent_remediation=True,
                    context={
                        'backend': backend,
                        'display_name': display_name,
                        'attempted_packages': packages,
                        'healed_during_loop': healed,
                        'probe_err_file': probe_err_path(backend),
                    },
                )
            except Exception:
                # Never let observability break the install path
                pass

    if all_ok and progress_cb:
        progress_cb(f"{display_name} packages installed successfully")

    return all_ok, f"{'All' if all_ok else 'Some'} packages installed for {backend}"


# ── Generic transitive-dep self-heal ──────────────────────────────────
#
# Catches the chatterbox-librosa class of failure: upstream package
# imports a runtime dep that isn't in its install_requires.  Pip
# completes "successfully", top-level `find_spec` returns True, but
# the deep import chain blows up.  This loop runs the same deep probe
# the runtime uses (subprocess `import <required_pkg>`), parses the
# probe's already-written probe_<backend>.err (tts._torch_probe.probe_err_path)
# for ModuleNotFoundError, pip-installs the missing module, retries.
#
# Pure SRP: this function does ONE thing — find + install the
# transitive deps that the engine's runtime import chain reveals.  No
# duplicated install logic (uses _run_pip), no duplicated probe logic
# (uses _torch_probe.check_backend_runnable), no parallel cache (uses
# _invalidate_import_cache).
_MISSING_MODULE_RE = re.compile(
    r"ModuleNotFoundError:\s+No module named ['\"]([^'\"]+)['\"]"
)
# transformers' `dependency_versions_check` raises this format when a
# transitive dep is installed but pinned too low.  Example seen 2026-04-27
# in probe_chatterbox_turbo.err:
#   ImportError: regex>=2025.10.22 is required for a normal functioning
#   of this module, but found regex==2024.11.6.
# Without this pattern, self-heal exits with `installing []` and the
# user sees "Chatterbox Turbo Failed".  Captured group is the package
# name; install path uses `pip install -U <pkg>` to upgrade past the
# floor.
_VERSION_MISMATCH_RE = re.compile(
    r"ImportError:\s+([A-Za-z_][\w.\-]*)\s*[<>=!~]",
)


def _self_heal_missing_transitives(
    backend: str,
    max_iter: int = 3,
    progress_cb: Callable | None = None,
) -> tuple[bool, list[str]]:
    """Run the runtime deep-import probe; if it fails on a
    ModuleNotFoundError, install the missing module and retry.

    Returns (deep_probe_ok, [packages_installed_during_heal]).
    deep_probe_ok=False means the engine STILL won't work — caller
    should mark backend as failed.
    """
    # Resolve the required_package from HARTOS's spec.  No-op for
    # engines that don't declare one (espeak / piper / makeittalk —
    # the bundled / cloud paths).
    spec = _hartos_engine_registry().get(registry_engine_id(backend))
    required_pkg = getattr(spec, 'required_package', None) if spec else None
    if not required_pkg:
        return True, []  # nothing to probe; treat as healthy

    # Venv-eligible engines (install_target='venv') CANNOT be healed in
    # the main interpreter — chatterbox-tts hard-pins torch==2.6 vs
    # main's 2.11, parler-tts pins transformers<4.47 vs main's 5.x, etc.
    # Installing missing transitives into main env one-by-one only ever
    # exhausts the iter cap and surfaces "Chatterbox Turbo Failed" to
    # the user (witnessed 2026-04-29: legacy main-env chatterbox install
    # left over from pre-venv-routing builds keeps tripping this probe).
    # Bail out: callers fall back to the next engine in the ladder, and
    # the venv install path (line ~1313) creates the venv when the user
    # explicitly triggers install.  Treats unhealable-in-main as "not
    # installed yet" rather than "failed".
    if getattr(spec, 'install_target', 'main') == 'venv':
        return True, []

    try:
        from tts._torch_probe import _resolve_paths, answer_when_known
    except Exception:
        return True, []  # probe unavailable in dev mode — treat as healthy

    # Probe requires a frozen python-embed bundle to run the deep
    # subprocess import.  In dev mode (running from source, not a
    # frozen .exe), `_resolve_paths()` returns False, and a direct
    # call to check_backend_runnable would return False without ever
    # actually running the probe — indistinguishable from "probe ran
    # and the engine is broken".  Treat unavailable-probe as healthy
    # so dev-mode + unit-test runs trust the pip-level signal that
    # called us; only frozen-build users get the deep-probe gate.
    if not _resolve_paths():
        return True, []

    err_file = probe_err_path(backend)

    healed: list[str] = []
    for iteration in range(max_iter):
        _invalidate_import_cache()
        _ran = answer_when_known(backend, required_pkg)
        if _ran is None:
            # Not even a probe of the full length finished: that says
            # nothing about the packages, so nothing is judged failed on
            # it (the same rule as a probe that cannot run, above).
            logger.info(
                "Self-heal: the import check of '%s' did not finish; "
                "not counted as a failed install", backend)
            return True, healed
        if _ran:
            return True, healed

        # Deep probe failed — read the error file the probe just wrote
        if not os.path.isfile(err_file):
            return False, healed
        try:
            with open(err_file) as _ef:
                err_text = _ef.read()
        except Exception:
            return False, healed

        # Two recognised failure shapes — try in order:
        #  1. ModuleNotFoundError → install missing top-level package.
        #  2. ImportError: pkg>=X is required (transformers' version-
        #     check format) → upgrade to satisfy the floor.
        m = _MISSING_MODULE_RE.search(err_text)
        if m:
            missing = m.group(1).split('.')[0]  # heal at top-level only
            # ``-U`` is required even for "missing" — when ~/.nunba/site-
            # packages/<pkg>/ already exists from a prior partial install,
            # pip --target SKIPS writing with the warning
            #   "Target directory ... already exists. Specify --upgrade
            #    to force replacement."
            # The previous code ran without -U, so the stale dir survived
            # untouched and the very next deep probe failed with the
            # same ModuleNotFoundError — auto-heal looked successful in
            # the log ("Successfully installed omegaconf-2.3.0") but the
            # probe stayed broken.  This was the root cause of the
            # chatterbox_turbo "missing for 'omegaconf'" loop on
            # Windows installs that had ever started a previous install.
            # The version-mismatch branch below already used -U for
            # exactly this reason; the two branches now match.
            #
            # The traceback names the IMPORT; pip needs the distribution.
            # `pip install coqpit` for a missing `coqpit` fetched the
            # abandoned original and broke coqui-tts outright (2026-09-20).
            pip_args = ['install', '-U', pip_name_for_import(missing)]
            heal_key = missing
            kind = 'missing'
        else:
            vm = _VERSION_MISMATCH_RE.search(err_text)
            if not vm:
                # Different kind of failure (e.g., DLL not found, runtime
                # error in __init__) — can't auto-heal; bail.
                return False, healed
            missing = vm.group(1).split('.')[0]
            # Upgrade-in-place: pip will pick the latest version that
            # satisfies the floor in the error message.  Use a distinct
            # heal_key so a prior plain-install of the same pkg this
            # run does not falsely abort the upgrade attempt.
            pip_args = ['install', '-U', missing]
            heal_key = f'{missing}@upgrade'
            kind = 'version-mismatch'

        if heal_key in healed:
            # Already attempted this exact remediation this run, probe
            # still fails — circular or the install lied; stop looping.
            return False, healed

        if progress_cb:
            progress_cb(
                f"Auto-healing {backend}: deep probe shows {kind} for "
                f"'{missing}' — installing..."
            )
        ok, msg = _run_pip(pip_args, progress_cb)
        if not ok:
            # Pip exited non-zero — but the package may STILL have
            # landed on disk before the failure (post-install dep
            # check, target-dir warning, harmless rc=2 from upstream
            # `Successfully installed` is now rescued in _run_pip
            # itself, but a hard rc=2 mid-write can still leave the
            # missing module importable).  Re-run the deep probe one
            # extra time before giving up; if the missing module is
            # now resolvable, the next iteration of the outer loop
            # will pick up whatever NEW transitive surfaces.
            _invalidate_import_cache()
            if answer_when_known(backend, required_pkg):
                logger.info(
                    "Self-heal: pip rc!=0 for '%s' but deep probe now "
                    "passes — treating as healed.", missing,
                )
                healed.append(heal_key)
                return True, healed
            # Probe still fails AND pip failed — log the FULL message
            # so future runs aren't blind to the carets-only line that
            # used to leak through the logger's width truncation.
            _msg_tail = msg[-1500:] if len(msg) > 1500 else msg
            logger.warning(
                "Self-heal pip install of '%s' for %s failed (full "
                "output trimmed to last 1500 chars; see %s for full):\n%s",
                missing, backend, _pip_log_path(pip_args), _msg_tail,
            )
            return False, healed
        healed.append(heal_key)
        # Loop re-runs deep probe

    # Exhausted max_iter — treat as failed
    logger.warning(
        f"Self-heal for {backend} hit max_iter={max_iter} after installing "
        f"{healed}; deep probe still fails"
    )
    return False, healed


def _clear_half_built_venv(engine: str, created_here: bool = False) -> None:
    """After a venv install's pip step failed: remove the venv when it is
    known to hold no engine, and only then.

    Live 28 Nov 2026: melotts' pip step failed and left a venv folder with
    python.exe and no ``melo``.  A reply's fallback later took the folder for
    a voice and stopped Whisper to start it.  Owner, the same day: clear and
    install from scratch when something half-built is in the way.

    Known to hold no engine means one of two things (review of 35266de3):
    this install created the venv (``created_here``: there was nothing in it
    before), or the venv's own interpreter says "No module named <engine>".
    A probe that timed out, or failed any other way, says nothing about the
    engine: a slow probe under load after an offline failed repair would
    have wiped a voice that works, and getting it back is a download of
    several GB.  So anything else keeps the venv.  When the engine's import
    name cannot be read, nothing is removed.  Never raises.
    """
    try:
        spec = (_hartos_engine_registry() or {}).get(engine)
        required = getattr(spec, 'required_package', None)
        if not required:
            return
        from tts import backend_venv
        if not created_here:
            rc, _out, err = backend_venv.invoke_in_venv(
                engine, required, [],
                timeout=backend_venv._IMPORT_PROBE_TIMEOUT, _probe_mode=True)
            # The file's one reading of the interpreter's own line
            # (_MISSING_MODULE_RE, as the heal step reads it).
            top = str(required).split('.')[0]
            missing = _MISSING_MODULE_RE.search(err or '')
            # Only the engine's own top package being absent says the venv
            # holds no engine.  A missing submodule of it ('melo.x') is a
            # broken engine that IS there: kept, for a repair to fix.
            if rc == 0 or not missing or missing.group(1) != top:
                return
        logger.warning(
            "[venv] %s: the install failed and its venv holds no '%s' (%s); "
            "removing the venv so the next install starts clean",
            engine, required,
            'made by this install' if created_here else 'its interpreter says so')
        backend_venv.wipe_venv(engine)
        if backend_venv.venv_path(engine).exists():
            # wipe_venv ignores what it cannot delete (a file held open on
            # Windows): say so, the folder is still half-built.
            logger.warning("[venv] %s: its venv could not be removed whole; "
                           "what is left is not a voice", engine)
    except Exception as exc:
        logger.warning("[venv] %s: could not clear its venv after a failed "
                       "install: %s", engine, exc)


def install_backend_full(backend: str,
                          progress_cb: Callable | None = None) -> tuple[bool, str]:
    """Full install: pip packages + model weights for a backend.

    This is the main entry point — called from ai_installer, /tts/setup-engine,
    and the LangChain Setup_TTS_Engine tool.
    Uses file-based lock to prevent concurrent installs across process restarts.
    """
    global _installing

    # The venv plans, the venvs, the workers and the install lock are
    # keyed by the HARTOS engine id, and some callers still use Nunba's
    # older name ('f5' for 'f5_tts').  Looked up under 'f5', F5's plan was
    # never found: the main path answered "No packages needed for f5"
    # and nothing was installed (audit 2026-11-17).  The lock goes by the
    # same id, so an install asked as 'f5' and one asked as 'f5_tts'
    # (or backend_venv.install_in_background, which takes this lock)
    # never pip into the same venv at once.
    engine = registry_engine_id(backend)

    if _installing.get(backend):
        return False, f"{INSTALL_IN_PROGRESS}{backend} installation already in progress"

    if not _acquire_file_lock(f'install_{engine}'):
        return False, f"{INSTALL_IN_PROGRESS}{backend} installation in progress (another Nunba instance)"

    with _install_lock:
        _installing[backend] = True

    try:
        display_name = BACKEND_DISPLAY_NAMES.get(backend, backend)
        if progress_cb:
            progress_cb(f"Setting up {display_name}...")

        # Step 1a: if this backend is venv-quarantined, route the pip
        # install into its dedicated venv instead of the main interp.
        # Track B, Phase 6: Indic Parler's parler-tts+transformers pins
        # collide with the main interpreter, so it lives in its own venv.
        # Looked up by the engine id resolved above, not the caller's name.
        venv_pkgs = BACKEND_VENV_PACKAGES.get(engine)
        if venv_pkgs:
            if progress_cb:
                progress_cb(
                    f"Step 1/2: Creating dedicated venv for {display_name} "
                    f"({len(venv_pkgs)} packages)..."
                )
            from tts import backend_venv as _bv
            from tts.backend_venv import ensure_venv, install_into_venv
            # Was there a venv before this install?  One made here holds
            # nothing a failed pip step could have left working.
            try:
                _venv_was_there = _bv._python_exe_in(_bv.venv_path(engine)).is_file()
            except Exception:
                _venv_was_there = True
            venv_python = ensure_venv(engine)
            # Stop the engine's worker before its venv changes: on Windows pip
            # cannot move a folder whose DLLs a running worker holds (torch's,
            # when the setup swaps in the GPU build).  It starts again on its
            # next use.
            _worker = venv_engine_worker(engine)
            if _worker is not None:
                try:
                    getattr(_worker, 'stop', lambda: None)()
                except Exception as _e:
                    logger.debug("worker stop before install skipped for %s: %s",
                                 backend, _e)
            venv_ok, venv_msg = install_into_venv(engine, venv_pkgs)
            if not venv_ok:
                _clear_half_built_venv(engine, created_here=not _venv_was_there)
                return False, f"venv install failed: {venv_msg}"
            pkg_ok, pkg_msg = True, venv_msg
            # Drop the "cannot run" answers cached before this install, as
            # the main-interpreter path does after pip; otherwise the engine
            # stays unpicked and TTSLoader.load reports its packages missing.
            _invalidate_import_cache()
            # Wire the HARTOS ToolWorker to spawn its dispatch subprocess
            # under THIS venv's python (#53 contract).  Without this,
            # install_target='venv' only routes the install — synth still
            # spawns under python-embed and re-hits the same version
            # conflicts.  Use the spec already in BACKEND_VENV_PACKAGES
            # path: HARTOS owns tool_module + tool_worker_attr.
            try:
                worker = venv_engine_worker(engine)
                if worker is not None:
                    worker.python_exe = str(venv_python)
                    getattr(worker, 'stop', lambda: None)()
            except Exception as _e:
                logger.debug("python_exe wire skipped for %s: %s", backend, _e)
        else:
            # Step 1b: normal main-interpreter install path.
            if progress_cb:
                progress_cb(f"Step 1/2: Installing Python packages for {display_name}...")
            pkg_ok, pkg_msg = install_backend_packages(backend, progress_cb)
            if not pkg_ok:
                return False, pkg_msg

        # Post-install patches for known compatibility issues
        _apply_post_install_patches(backend)

        # Step 2: Model weights (via huggingface_hub)
        if progress_cb:
            progress_cb(f"Step 2/2: Downloading model weights for {display_name}...")
        model_ok, model_msg = _download_model_weights(backend, progress_cb)

        # A voice that can speak through audio.cpp (tts.audio_cpp, owner
        # 2026-12-11) gets its server and GGUF now, after its venv, whose
        # eSpeak-ng it reads; the venv's own pipeline stays its fallback, so a
        # failure here changes nothing above.
        try:
            from tts import audio_cpp
            if engine in audio_cpp.GGUF:
                audio_cpp.install(backend)
        except Exception as _ae:
            logger.warning("audio.cpp set-up of %s skipped: %s", backend, _ae)

        success = pkg_ok and model_ok
        status = f"{'Ready' if success else 'Partial'}: packages={pkg_msg}, models={model_msg}"
        if progress_cb:
            if success:
                # Intentionally phrased so the frontend's
                # string-heuristic does NOT flip the banner to green
                # on install-complete.  The banner only turns green
                # after tts.tts_handshake.run_handshake emits a
                # tts_handshake event with status='ready'.  Install
                # success is a proxy signal; audio bytes are the
                # only truth.
                progress_cb(f"{display_name} installed — verifying voice...")
            else:
                progress_cb(f"{display_name} setup incomplete: {status}")

        if not model_ok and str(model_msg).startswith('needs '):
            # The reason, unwrapped: the catalog row reads "needs <KEY>:" to
            # come back by itself once the key is stored.
            return False, model_msg
        return success, status

    finally:
        _installing[backend] = False
        _release_file_lock(f'install_{engine}')


def _hf_cache_model_dir(model_id: str) -> Path:
    """Where the Hugging Face cache keeps ``model_id``."""
    hf_cache = Path.home() / '.cache' / 'huggingface' / 'hub'
    return hf_cache / f'models--{model_id.replace("/", "--")}'


def _cut_downloads(model_id: str) -> list:
    """The part-files a cut download of ``model_id`` left in the cache.

    huggingface_hub writes each file as ``blobs/<hash>.<id>.incomplete`` and
    renames it when the file is whole, so one that is still there is a
    download that stopped.  A later attempt from another process starts its
    own part-file and never finishes or removes these.
    """
    blobs = _hf_cache_model_dir(model_id) / 'blobs'
    try:
        return sorted(blobs.glob('*.incomplete'))
    except OSError:
        return []


def _clear_cut_downloads(model_id: str) -> None:
    """Remove the part-files of cut downloads, so the next download starts
    clean.  One another process is writing right now cannot be removed (it is
    open); that one is left, and it stays counted as a cut download."""
    for part in _cut_downloads(model_id):
        try:
            part.unlink()
        except OSError:
            pass


def _is_hf_model_cached(model_id: str) -> bool:
    """Check if a HuggingFace model is already cached (any location).

    In the standard cache a model counts only when its folder holds a
    snapshot and no cut download.  The folder alone is made by the first
    byte of a download: live 2026-11-28 a voice whose 2 GB had never
    finished (8 of 10 files, 12 part-files, 2.5 GB) was "Already
    downloaded" here, so setup never fetched it and its worker tried to,
    inside its start window, at every boot.
    """
    # Check standard HF cache
    model_dir = _hf_cache_model_dir(model_id)
    if model_dir.exists():
        snapshots = model_dir / 'snapshots'
        try:
            has_snapshot = any(
                f for rev in snapshots.iterdir() if rev.is_dir()
                for f in rev.iterdir())
        except OSError:
            has_snapshot = False
        if has_snapshot and not _cut_downloads(model_id):
            return True
    # Check ~/.nunba/models/tts/
    nunba_tts = Path.home() / '.nunba' / 'models' / 'tts'
    if nunba_tts.exists():
        # Model might be stored under a simplified name
        simple_name = model_id.split('/')[-1].lower()
        for entry in nunba_tts.iterdir():
            if simple_name in entry.name.lower():
                return True
    return False


def _apply_post_install_patches(backend: str):
    """Apply source patches for known package compatibility issues."""
    if backend == 'indic_parler':
        # parler_tts dac_wrapper calls model.decode(audio_values) but HF's
        # DACModel.decode() expects keyword arg 'quantized_representation'.
        user_sp = get_user_site_packages()
        target = os.path.join(user_sp, 'parler_tts', 'dac_wrapper', 'modeling_dac.py')
        if os.path.isfile(target):
            try:
                with open(target) as f:
                    src = f.read()
                old = 'audio_values = self.model.decode(audio_values)'
                new = ('try:\n'
                       '            audio_values = self.model.decode(audio_values)\n'
                       '        except TypeError:\n'
                       '            audio_values = self.model.decode(quantized_representation=audio_values)')
                if old in src and 'except TypeError' not in src:
                    src = src.replace(old, new)
                    with open(target, 'w') as f:
                        f.write(src)
                    logger.info("Patched parler_tts DACModel.decode() for HF compatibility")
            except Exception as e:
                logger.debug(f"DAC decode patch skipped: {e}")


class _WeightsRefused(Exception):
    """A Hugging Face repo refused a weight download.  str() is the answer
    setup gives.  A gated repo with no stored token answers "needs
    HEVOLVE_HF_TOKEN: ...": the catalog row keeps that failure and brings the
    row back by itself once the key is stored (HARTOS ModelEntry.
    setup_failure_current)."""

def _hub_snapshot_download(repo_id: str, used_by: str = 'voice setup',
                           engine: str = '', **kwargs):
    """huggingface_hub.snapshot_download with the owner's token, answering a
    gated or missing repo as _WeightsRefused instead of a raw HTTP error that
    raised out of setup.  The token lookup and both gated answers (no key:
    the owner is asked once; a key the repo refuses: nobody is asked) are
    HARTOS's, the ones the voice worker uses.  ``engine`` is the voice's
    registry id: HARTOS words the ask from it (rv_66voice S2), so the voice
    has one name whether its download or its worker hit the gate."""
    from hartos.ai_key_vault import gated_weights_answer, hf_token
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import GatedRepoError, HfHubHTTPError, RepositoryNotFoundError
    token = hf_token()
    if token:
        kwargs.setdefault('token', token)

    def gated():
        return _WeightsRefused(
            gated_weights_answer(repo_id, used_by, voice=engine))

    # Most specific first: GatedRepoError is a RepositoryNotFoundError, and
    # both are HfHubHTTPError.
    try:
        return snapshot_download(repo_id, **kwargs)
    except GatedRepoError:
        raise gated()
    except RepositoryNotFoundError:
        raise _WeightsRefused(f"repository does not exist: {repo_id}")
    except HfHubHTTPError as e:
        status = getattr(getattr(e, 'response', None), 'status_code', None)
        if status not in (401, 403):
            raise
        raise gated()


def _answers_refused_downloads(download):
    """Every branch of _download_model_weights downloads through
    _hub_snapshot_download; this turns a refusal into the (False, answer)
    setup reports.  The owner was already asked for a missing key, once, by
    ai_key_vault.gated_weights_answer."""
    import functools

    @functools.wraps(download)
    def answered(backend, progress_cb=None):
        try:
            return download(backend, progress_cb)
        except _WeightsRefused as refused:
            return False, str(refused)
    return answered


@_answers_refused_downloads
def _download_model_weights(backend: str,
                             progress_cb: Callable | None = None) -> tuple[bool, str]:
    """Download model weights from HuggingFace for a backend.

    Checks ~/.cache/huggingface/hub/ AND ~/.nunba/ before downloading.
    Every download goes through _hub_snapshot_download (the stored token,
    and a gated or missing repo answered instead of raised), except
    DviTTS-Nano's, which HARTOS's model_storage fetches into its own model
    folder at a pinned revision (dvitts_tool.ensure_weights).
    """
    try:
        import huggingface_hub  # noqa: F401  (is the hub installed at all)
    except ImportError:
        return False, "huggingface_hub not available"

    def snapshot_download(repo_id, **kwargs):   # its key ask names this voice
        path = _hub_snapshot_download(
            repo_id, engine=registry_engine_id(backend), **kwargs)
        # Every file is whole now.  Part-files still there are from earlier
        # attempts that stopped; removing them only after a finished
        # download keeps them as the evidence while it has not finished.
        _clear_cut_downloads(repo_id)
        return path

    if backend in ('chatterbox_turbo', 'chatterbox_multilingual'):
        model_id = 'ResembleAI/chatterbox-turbo'
        if _is_hf_model_cached(model_id):
            return True, "Already downloaded"
        if progress_cb:
            progress_cb("Downloading Chatterbox Turbo model (~2GB)...")
        snapshot_download(model_id)
        return True, "Model downloaded"

    elif backend == 'indic_parler':
        model_id = 'ai4bharat/indic-parler-tts'
        if _is_hf_model_cached(model_id):
            return True, "Already downloaded"
        if progress_cb:
            progress_cb("Downloading Indic Parler TTS model (~3.5GB)...")
        snapshot_download(model_id)
        return True, "Model downloaded"

    elif backend == 'cosyvoice3':
        # CosyVoice3 uses a cloned repo path, not standard HF cache
        cosyvoice_dir = os.path.join(
            os.path.expanduser('~'), 'PycharmProjects', 'CosyVoice',
            'pretrained_models', 'CosyVoice3-0.5B')
        if os.path.isdir(cosyvoice_dir):
            return True, "Already downloaded"
        # Also check HF cache
        if _is_hf_model_cached('FunAudioLLM/Fun-CosyVoice3-0.5B-2512'):
            return True, "Already downloaded"
        if progress_cb:
            progress_cb("Downloading CosyVoice3 model (~4GB)...")
        os.makedirs(cosyvoice_dir, exist_ok=True)
        snapshot_download('FunAudioLLM/Fun-CosyVoice3-0.5B-2512',
                          local_dir=cosyvoice_dir)
        return True, "Model downloaded"

    elif registry_engine_id(backend) == 'f5_tts':   # asked as 'f5' or 'f5_tts'
        model_id = 'SWivid/F5-TTS'
        if _is_hf_model_cached(model_id):
            return True, "Already downloaded"
        if progress_cb:
            progress_cb("Downloading F5-TTS model (~2GB)...")
        snapshot_download(model_id)
        return True, "Model downloaded"

    elif backend == 'neutts_air':
        # NeuTTS Air — Q4 GGUF backbone (~600MB) + NeuCodec decoder
        # (~50MB) on HuggingFace.  The neutts package's NeuTTS()
        # constructor downloads them lazily on first synth call, but
        # we proactively snapshot here so the install screen doesn't
        # leave the user waiting for the next chat to fetch ~650MB.
        # Skip download if either model is already cached — covers
        # the case where the user installed neutts_air for the
        # second time (re-running the installer is idempotent).
        backbone_id = 'neuphonic/neutts-air-q4-gguf'
        codec_id = 'neuphonic/neucodec'
        if _is_hf_model_cached(backbone_id) and _is_hf_model_cached(codec_id):
            return True, "Already downloaded"
        if progress_cb:
            progress_cb("Downloading NeuTTS Air model (~650MB)...")
        try:
            if not _is_hf_model_cached(backbone_id):
                snapshot_download(backbone_id)
            if not _is_hf_model_cached(codec_id):
                snapshot_download(codec_id)
        except _WeightsRefused:
            raise   # answered by _answers_refused_downloads, key ask included
        except Exception as e:
            return False, f"NeuTTS download failed: {e}"
        return True, "Model downloaded"

    elif backend == 'dvitts_nano':
        # DviTTS-Nano (#127): its files at the pinned revision into its own
        # model folder through HARTOS model_storage (dvitts_tool.ensure_weights,
        # the one place that names repo, revision and files).  Here, at setup,
        # so the first Hindi reply never waits ~331 MB inside the worker's
        # start window; the worker's own call then finds them complete.
        try:
            from integrations.service_tools import dvitts_tool
        except Exception as e:
            return False, f"DviTTS-Nano unavailable: {e}"
        if progress_cb:
            progress_cb("Downloading DviTTS-Nano voice (~330MB)...")
        if not dvitts_tool.ensure_weights():
            return False, "DviTTS-Nano download failed"
        return True, "Model downloaded"

    elif backend == 'piper':
        # Piper voices are tiny (~20MB), downloaded by PiperTTS._ensure_loaded
        # Check if default voice exists in ~/.nunba/piper/voices/
        piper_voices = Path.home() / '.nunba' / 'piper' / 'voices'
        if piper_voices.exists() and any(piper_voices.iterdir()):
            return True, "Piper voice already downloaded"
        return True, "Piper downloads voices on first use (~20MB)"

    return True, "No model download needed"


def _invalidate_import_cache():
    """Clear ALL import-related caches so newly installed packages are
    detected on the very next probe.  Three independent caches sit
    between the install path and the runnable check:

      1. TTSEngine._import_check_cache       (per-package, in-process)
      2. importlib's internal finder cache   (in-process)
      3. _torch_probe._backend_cache         (per-backend, in-process,
                                              keys the subprocess
                                              import probe — was the
                                              missed one that caused
                                              chatterbox-librosa
                                              self-heal to spin: pip
                                              installed librosa, this
                                              fn cleared (1) and (2)
                                              but NOT (3), so the next
                                              probe call returned the
                                              stale pre-install False
                                              instead of re-running
                                              the subprocess.)

    Cheap to clear all three, expensive to forget any one of them.
    """
    # 1. TTSEngine's static cache
    try:
        from tts.tts_engine import TTSEngine
        TTSEngine._import_check_cache.clear()
    except Exception:
        pass

    # 2. importlib finders
    importlib.invalidate_caches()

    # 3. _torch_probe per-backend subprocess result cache
    try:
        from tts import _torch_probe as _tp
        _tp._backend_cache.clear()
    except Exception:
        pass

    # Re-add python-embed to sys.path if not present (edge case after pip install)
    sp = get_embed_site_packages()
    if sp and sp not in sys.path:
        sys.path.append(sp)


def make_chat_progress_callback(user_id: str = '', job_type: str = 'tts_setup'):
    """Create a progress callback that pushes updates to the chat view.

    Sends setup progress as SSE events that the frontend renders
    as a SetupProgressCard in the chat messages.
    """
    _step_count = [0]

    def _push_progress(message: str):
        _step_count[0] += 1
        event_data = {
            'type': 'setup_progress',
            'job_type': job_type,
            'step': _step_count[0],
            'message': message,
            'timestamp': time.time(),
        }

        # Log always
        logger.info(f"[{job_type}] Step {_step_count[0]}: {message}")

        # Push to frontend via SSE (broadcast_sse_event in main.py)
        try:
            import sys as _sys
            main_mod = _sys.modules.get('__main__')
            if main_mod and hasattr(main_mod, 'broadcast_sse_event'):
                main_mod.broadcast_sse_event('setup_progress', event_data,
                                             user_id=user_id or None)
        except Exception:
            pass

    return _push_progress


def get_backend_status() -> dict[str, dict]:
    """Get installation status for all TTS backends.

    Returns dict of backend → {installed, has_model, display_name, packages_missing}.

    For venv-quarantined backends (Track B, Phase 6), readiness is
    determined by `backend_venv.is_venv_healthy(<backend>, <probe>)`
    rather than by main-interpreter find_spec — the backend's
    packages live in its dedicated venv and are never importable
    from the main process.
    """
    # Probe module per venv backend — single source of truth so UI
    # reflects reality post-install.  Mapping is backend_id → import
    # name that ``backend_venv.is_venv_healthy`` runs in the venv's
    # python to confirm a usable install.
    _VENV_PROBE = {
        'indic_parler': 'parler_tts',
        # NeuTTS Air — installs the ``neutts`` PyPI package into a
        # dedicated venv (install_target='venv' on the HARTOS spec).
        # Probe imports ``neutts`` from the venv's python, mirroring
        # the parler_tts probe above.
        'neutts_air':   'neutts',
    }

    status = {}
    for backend, packages in BACKEND_PACKAGES.items():
        # A Nunba name ('f5') is judged by the venv of its registry id
        # ('f5_tts'), not by its empty main-interpreter plan.
        engine = registry_engine_id(backend)
        if engine in BACKEND_VENV_PACKAGES:
            # Venv-quarantined: ask backend_venv, not main interpreter.
            try:
                from tts.backend_venv import is_venv_healthy
                healthy = is_venv_healthy(engine, _VENV_PROBE.get(engine))
            except Exception:
                healthy = False
            status[backend] = {
                'display_name': BACKEND_DISPLAY_NAMES.get(backend, backend),
                'installed': healthy,
                'packages_missing': (
                    [] if healthy else list(BACKEND_VENV_PACKAGES[engine])
                ),
                'installing': _installing.get(backend, False),
                'venv_backed': True,
            }
            continue

        missing = []
        for pkg in packages:
            # `_canonical_import_name` strips the pip version spec before
            # the import-name lookup — see J67 regression note on
            # `importlib.util.find_spec` crashing on unstripped specs.
            if not is_package_installed(_canonical_import_name(pkg)):
                missing.append(pkg)

        status[backend] = {
            'display_name': BACKEND_DISPLAY_NAMES.get(backend, backend),
            'installed': len(missing) == 0,
            'packages_missing': missing,
            'installing': _installing.get(backend, False),
        }
    return status


def get_recommended_backends(vram_gb: float = 0, has_gpu: bool = False) -> list[str]:
    """Get list of recommended backends for this hardware."""
    from tts.tts_engine import ENGINE_CAPABILITIES
    recommended = []
    for backend, cap in ENGINE_CAPABILITIES.items():
        required_vram = cap.get('vram_gb', 0)
        if required_vram == 0:
            recommended.append(backend)
        elif has_gpu and vram_gb >= required_vram:
            recommended.append(backend)
    return recommended
