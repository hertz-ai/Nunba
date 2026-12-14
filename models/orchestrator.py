"""
ModelOrchestrator — Nunba shim.

Re-exports the canonical ModelOrchestrator from HARTOS and provides
Nunba-specific ModelLoader implementations for LLM, TTS, STT, and VLM.
All existing ``from models.orchestrator import ...`` imports continue to
work unchanged.

The singleton is shared with HARTOS so that both
``integrations.service_tools.model_orchestrator.get_orchestrator()`` and
``models.orchestrator.get_orchestrator()`` return the same instance.
"""

import logging
import sys

# Access the HARTOS module for shared singleton management
import integrations.service_tools.model_orchestrator as _hartos_mod

# ── Re-export canonical types from HARTOS ─────────────────────────
from integrations.service_tools.model_orchestrator import (  # noqa: F401
    ModelEntry,
    ModelLoader,
    ModelOrchestrator,
)

# Ensure Nunba's get_catalog() (with populators) is used
from models.catalog import ModelCatalog, ModelType, get_catalog  # noqa: F401

# Catalog entry id -> Nunba TTS backend name (the one rule, owned by
# tts_engine).  Bound at import so a test that swaps tts.tts_engine in
# sys.modules for a mock engine still resolves names through the real rule.
from tts.tts_engine import catalog_entry_backend

logger = logging.getLogger('NunbaModelOrchestrator')


# ── Nunba-specific ModelLoader implementations ────────────────────


def _entry_to_preset(entry: ModelEntry):
    """Reconstruct a ModelPreset from a catalog ModelEntry.

    The catalog populator (models/catalog.py::populate_llm_presets) stores all
    download-specific fields inside ``entry.files`` and ``entry.repo_id``, so
    this helper is the single place that knows the mapping.  Callers never need
    to import MODEL_PRESETS just to get file paths or repo URLs.

    Returns a ModelPreset instance, or None if the entry lacks required fields.
    """
    from llama.llama_installer import ModelPreset
    file_name = entry.files.get('model')
    if not file_name:
        return None
    # repo_id is stored both on entry.repo_id (canonical) and files['repo']
    # (redundant copy added by populate_llm_presets for belt-and-suspenders).
    repo_id = entry.repo_id or entry.files.get('repo', '')
    has_vision = entry.capabilities.get('has_vision', False)
    mmproj_file = entry.files.get('mmproj') if has_vision else None
    mmproj_source = entry.files.get('mmproj_source') if has_vision else None
    # Size, in ONE unit, preferring the exact count the populator recorded.
    # ``disk_gb`` is rounded to one decimal place for display, so rebuilding a
    # size from it alone loses up to ~51 MiB — the 4B went out as 2910 and came
    # back as 2867.  capabilities['weight_bytes'] carries the byte-exact value
    # (written by BOTH populators: Nunba's models/catalog.py and HARTOS's
    # _populate_llm_models), so the round trip is lossless whenever the entry
    # came from one of them.  Entries registered by hand through the admin UI
    # have only disk_gb, and keep the documented GiB -> MiB derivation.
    weight_bytes = (entry.capabilities or {}).get('weight_bytes')
    if not isinstance(weight_bytes, (int, float)) or weight_bytes <= 0:
        weight_bytes = int(round((entry.disk_gb or 0) * 1024)) * (1024 ** 2)
    return ModelPreset(
        display_name=entry.name,
        repo_id=repo_id,
        file_name=file_name,
        size_bytes=int(weight_bytes),
        description='',          # not needed for load/download operations
        has_vision=has_vision,
        mmproj_file=mmproj_file,
        mmproj_source_file=mmproj_source,
        min_build=entry.min_build,
    )


class LlamaLoader(ModelLoader):
    """Loader for LLM models via llama.cpp.

    All operations are driven purely by the ModelCatalog entry — no direct
    import of MODEL_PRESETS is needed here.  The canonical preset data lives in
    llama_installer.py; populate_llm_presets() in models/catalog.py translates
    it into ModelEntry.files so this loader can reconstruct a ModelPreset via
    _entry_to_preset() without going back to the source list.
    """

    def _resolve_preset_and_index(self, entry: ModelEntry):
        """Return (preset, index) by matching the catalog entry against MODEL_PRESETS.

        Index is needed so LlamaConfig can persist ``selected_model_index``.
        Falls back to a catalog-reconstructed preset (index=None) if the entry
        can't be matched — e.g. a user-added model not in the built-in list.
        """
        from llama.llama_installer import MODEL_PRESETS
        file_name = entry.files.get('model', '')
        for i, p in enumerate(MODEL_PRESETS):
            if p.file_name == file_name or p.display_name == entry.name:
                return p, i
        # Not in the built-in list — reconstruct from catalog fields.
        return _entry_to_preset(entry), None

    def load(self, entry: ModelEntry, run_mode: str) -> bool:
        try:
            from llama.llama_config import LlamaConfig
            config = LlamaConfig()
            if entry.files.get('local_dir'):
                config.installer.models_dir = config.installer.resolve_models_dir(
                    entry.files['local_dir'])
            preset, idx = self._resolve_preset_and_index(entry)
            if not preset:
                logger.error(f"LLM preset not found for catalog entry: {entry.id}")
                return False
            if idx is not None:
                config.config['selected_model_index'] = idx
            # The mode reaches the spawn as said (projector_offload.md D3);
            # it was reduced to use_gpu = (run_mode == 'gpu').
            config.set_run_mode(run_mode)
            config.config['llm_mode'] = 'local'
            config._save_config()
            return config.start_server(model_preset=preset)
        except Exception as e:
            logger.error(f"LLM load failed: {e}")
            return False

    def unload(self, entry: ModelEntry) -> None:
        try:
            from llama.llama_config import LlamaConfig
            config = LlamaConfig()
            config.stop_server()
        except Exception as e:
            logger.warning(f"LLM unload failed: {e}")

    def download(self, entry: ModelEntry) -> bool:
        try:
            from llama.llama_installer import LlamaInstaller
            installer = LlamaInstaller(models_dir=entry.files.get('local_dir'))
            preset, _ = self._resolve_preset_and_index(entry)
            if not preset:
                logger.error(f"LLM download: no preset for {entry.id}")
                return False
            # The person's own Download is the yes; the download is held to
            # the room on disk first, the caption model's room check
            # (llama_config.model_files_room, #323 C / F1).
            from llama.llama_config import model_files_room
            _missing, _need, verdict, why = model_files_room(installer, preset)
            if verdict == 'no_room':
                logger.error(f"LLM download: {preset.display_name} was not downloaded: {why}")
                return False
            if not installer.download_model(preset):
                return False
            # Record WHERE the weights landed. The loader that fetched them
            # is the only thing that knows without guessing, and the catalog
            # is where everything else looks: mark_downloaded reads the
            # artifact from here (architecture, MoE split, MTP head), and
            # installer.get_model_path's own "canonical catalog lookup
            # first" branch reads entry.local_path -- a field that until now
            # did not exist, so that lookup always fell through to a
            # filename walk across ~/.nunba, ~/.trueflow, ~/.ollama and the
            # HF cache on every call.
            #
            # Best-effort: a path we cannot resolve leaves the row exactly
            # as it is today.
            try:
                resolved = installer.get_model_path(preset)
                if resolved:
                    entry.local_path = str(resolved)
            except Exception as pe:
                logger.info(f"LLM download: path not recorded for "
                            f"{entry.id}: {pe}")
            return True
        except Exception as e:
            logger.error(f"LLM download failed: {e}")
            return False

    def is_downloaded(self, entry: ModelEntry) -> bool:
        try:
            from llama.llama_installer import LlamaInstaller
            installer = LlamaInstaller(models_dir=entry.files.get('local_dir'))
            preset, _ = self._resolve_preset_and_index(entry)
            if preset:
                return installer.is_model_downloaded(preset)
        except Exception:
            pass
        return False

    def is_loaded(self, entry: ModelEntry) -> bool:
        """Live HTTP probe of llama-server, not the catalog flag.

        Same pattern as TTSLoader.is_loaded (line 283), STTLoader.is_loaded
        (line 503), and VLMLoader.is_loaded (line 710) — every other
        loader in this file overrides is_loaded with a live signal.
        LlamaLoader was the lone exception, which is why an external
        crash of llama-server (CUDA hang, OOM, segfault) left
        entry.loaded=True permanently and ensure_loaded_async returned
        "Model already loaded" without respawning.  See task #80 — the
        14-minute "Draft boot decision" loop on 2026-05-04 was caused
        by exactly this divergence.

        check_llama_health() is the canonical liveness probe (defined
        at llama_config.py:2114) — it sweeps configured port + 8082 +
        8081 + 8080 with a 1s timeout and returns True iff at least
        one /health endpoint replies 200.  Using it here means the
        orchestrator's "is this loaded" query reflects the actual
        process state, not a stale flag.
        """
        try:
            from llama.llama_config import check_llama_health
            return bool(check_llama_health())
        except Exception:
            # If the probe itself fails (e.g. import error, network
            # stack down), fall back to the catalog flag rather than
            # reporting a working server as dead.  Conservative — we'd
            # rather over-report alive than spuriously evict + reload.
            return bool(getattr(entry, 'loaded', False))


class TTSLoader(ModelLoader):
    """Loader for TTS engines via tts_engine + subprocess ToolWorker.

    Download installs pip packages + CUDA torch.
    Load eagerly spawns the ToolWorker subprocess so admin UI "Load"
    actually puts the model in VRAM and the catalog state reflects
    reality (not just "packages are installed").
    Unload stops the ToolWorker and releases VRAM.
    is_loaded probes the live subprocess rather than reading entry flags,
    so stale state, crashes, and idle auto-stops are visible to callers.

    The mapping backend_name → (tool module, ToolWorker attribute) lives
    in the canonical ENGINE_REGISTRY in tts_router.py. This loader reads
    those fields — no duplicate table here.
    """

    @staticmethod
    def _registry_key(entry: ModelEntry) -> str:
        """HARTOS ENGINE_REGISTRY key for a catalog entry:
        'tts-neutts-air' -> 'neutts_air'.  Uses the canonical inverse
        in tts_router (strips only a LEADING 'tts-', then '-' -> '_')."""
        from integrations.channels.media.tts_router import catalog_id_to_engine_id
        return catalog_id_to_engine_id(entry.id)

    def _backend_name(self, entry: ModelEntry) -> str:
        """Nunba backend constant the TTS engine, installer and handshake
        take: 'tts-f5-tts' -> 'f5', 'tts-neutts-air' -> 'neutts_air'.
        CPU-fallback ids (tts_engine._CPU_FALLBACK_CATALOG_IDS:
        pocket_tts, espeak, luxtts) resolve to Piper, the engine that
        speaks for them in Nunba (it cannot create those backends), so
        load/validate check the voice that actually runs.  Other engines
        Nunba has no constant for keep their registry key.  The one rule:
        tts_engine.catalog_entry_backend."""
        return catalog_entry_backend(entry.id)

    def _get_tool_worker(self, entry: ModelEntry):
        """Return the ToolWorker instance for this entry, or None if
        this backend is CPU-only (no subprocess needed).

        Reads tool_module + tool_worker_attr from ENGINE_REGISTRY — the
        single source of truth for TTS engine metadata.
        """
        try:
            from integrations.channels.media.tts_router import ENGINE_REGISTRY
        except ImportError:
            return None
        spec = ENGINE_REGISTRY.get(self._registry_key(entry))
        if spec is None or not spec.tool_module or not spec.tool_worker_attr:
            return None
        try:
            import importlib
            mod = importlib.import_module(spec.tool_module)
            return getattr(mod, spec.tool_worker_attr, None)
        except Exception as e:
            logger.warning(f"TTSLoader: import {spec.tool_module} failed: {e}")
            return None

    def download(self, entry: ModelEntry) -> bool:
        """Install TTS backend packages (pip) + CUDA torch if needed."""
        backend_name = self._backend_name(entry)
        try:
            from tts.package_installer import install_backend_full
            logger.info(f"TTS download: installing backend '{backend_name}'")
            ok, result = install_backend_full(backend_name)
            if ok:
                logger.info(f"TTS backend '{backend_name}' installed successfully")
            else:
                logger.warning(f"TTS backend '{backend_name}' install failed: {result}")
            return ok
        except ImportError:
            logger.warning("package_installer not available for TTS download")
            return False
        except Exception as e:
            logger.error(f"TTS download failed for '{backend_name}': {e}")
            return False

    def load(self, entry: ModelEntry, run_mode: str) -> bool:
        """Eagerly start the ToolWorker (GPU) or validate the backend (CPU).

        For GPU backends, this spawns the subprocess and waits for the
        READY handshake, so when this returns True the model really is
        resident in VRAM.
        """
        backend_name = self._backend_name(entry)

        # 1. Package availability check (shared by all backends)
        try:
            from tts.tts_engine import TTSEngine
            engine = TTSEngine(prefer_gpu=(run_mode == 'gpu'), auto_init=False)
            can_run = engine._can_run_backend(backend_name)
            # The install gate asks the engine's environment again, past the
            # answer cached before an install.  When it finds the engine
            # already runnable (True), judge it again instead of reporting
            # packages missing right after a successful download.
            if not can_run and engine._try_auto_install_backend(backend_name) is True:
                can_run = engine._can_run_backend(backend_name)
            if not can_run:
                logger.info(f"TTS backend {backend_name} install triggered")
                entry.loaded = False
                entry.error = f"{backend_name} packages missing"
                return False
        except Exception as e:
            logger.error(f"TTS load check failed: {e}")
            entry.loaded = False
            entry.error = str(e)
            return False

        # 2. CPU-only backends: nothing more to do, they load lazily.
        worker = self._get_tool_worker(entry)
        if worker is None:
            logger.info(f"TTS backend {backend_name} is CPU-only (no worker)")
            entry.loaded = True
            entry.device = 'cpu'
            entry.error = None
            return True

        # 3. GPU backends: the weights first, then the worker.  A worker
        # started without them fetches them inside its start window; a
        # download longer than that window was killed and begun again at
        # every boot, with VRAM booked and the speech-in model put off the
        # GPU for it each time (chatterbox_turbo, live 2026-11-28).  Setup's
        # own download has no window, and answers "Already downloaded"
        # without the network when the weights are whole.
        try:
            from tts.package_installer import _download_model_weights
            weights_ok, weights_msg = _download_model_weights(backend_name)
        except Exception as e:
            weights_ok, weights_msg = False, f"weights download failed: {e}"
        if not weights_ok:
            logger.warning(
                f"TTS backend {backend_name} not started: {weights_msg}")
            # The row keeps it, as it keeps a failed install: the same
            # download is not run at every boot, and select_best moves on
            # (a "needs <KEY>: ..." answer returns once the key is stored).
            from tts.tts_engine import _remember_setup_failure
            _remember_setup_failure(backend_name, weights_msg)
            entry.loaded = False
            entry.error = weights_msg
            return False

        try:
            # Sync idle_timeout from the catalog entry so the admin UI's
            # "idle auto-stop" setting takes effect on this instance
            # (not just the hardcoded default in the tool module).
            idle_s = getattr(entry, 'idle_timeout_s', None)
            if idle_s is not None and hasattr(worker, 'set_idle_timeout'):
                try:
                    worker.set_idle_timeout(float(idle_s))
                except Exception:
                    pass

            worker._get_or_start()
            entry.loaded = True
            entry.device = 'cuda' if run_mode == 'gpu' else run_mode
            entry.error = None
            logger.info(f"TTS backend {backend_name} subprocess READY ({entry.device})")
            return True
        except Exception as e:
            logger.error(f"TTS worker spawn failed for {backend_name}: {e}")
            entry.loaded = False
            entry.error = f"worker spawn failed: {e}"
            return False

    def unload(self, entry: ModelEntry) -> None:
        """Stop the ToolWorker subprocess (if any) and release VRAM."""
        worker = self._get_tool_worker(entry)
        if worker is None:
            # CPU-only backend — nothing to stop
            entry.loaded = False
            entry.device = None
            return
        try:
            worker.stop()
            entry.loaded = False
            entry.device = None
            entry.error = None
            logger.info(f"TTS backend {self._backend_name(entry)} worker stopped")
        except Exception as e:
            logger.warning(f"TTS unload failed for {entry.id}: {e}")
            entry.error = str(e)

    def is_loaded(self, entry: ModelEntry) -> bool:
        """Live probe of worker subprocess, not catalog flag."""
        worker = self._get_tool_worker(entry)
        if worker is None:
            return bool(getattr(entry, 'loaded', False))  # CPU-only
        return worker.is_alive()

    def is_downloaded(self, entry: ModelEntry) -> bool:
        pkg = entry.files.get('package') or entry.repo_id
        if pkg:
            import importlib.util
            return importlib.util.find_spec(pkg.replace('-', '_')) is not None
        return False

    def validate(self, entry: ModelEntry) -> tuple:
        """Canned TTS probe: synthesize the English greeting and verify
        real audio came out (≥10KB + duration ≥0.5s).

        Delegates to ``tts.tts_handshake.run_handshake`` — the SAME code
        path that drives the first-run "Voice engine ready" banner, which
        itself delegates to ``tts.verified_synth.verify_backend_synth``.
        By reusing the canonical handshake we keep ONE definition of
        "what counts as a real TTS signal":

            install-validation here  ─┐
                                      ├─► run_handshake(engine, backend,
            first-run banner flip ────┤      lang='en', broadcast=False,
                                      │      play_audio=False)
            "Retry" + swap-backend ───┘

        Any future tightening of the bar (e.g. phonetic-similarity,
        SNR floor) lands in run_handshake once and every checkpoint
        inherits it — no parallel probe to drift.

        Deterministic input (canonical ``GREETINGS['en']`` phrase from
        ``core.constants``), runs in-process (no network egress, no user
        PII in the synth text), ``broadcast=False`` so the probe doesn't
        emit SSE events to the UI, ``play_audio=False`` so the install
        machine doesn't beep.  Invalidates any stale handshake cache for
        this backend first so a pre-install negative verdict doesn't
        spuriously fail the fresh probe.

        Returns:
            (True,  'synthesized {bytes}B, {duration:.2f}s') on pass
            (False, reason) on fail
        """
        backend_name = self._backend_name(entry)
        try:
            from tts.tts_engine import get_tts_engine
            from tts.tts_handshake import invalidate, run_handshake
        except ImportError as e:
            return (False, f'TTS imports failed: {e}')

        try:
            engine = get_tts_engine()
        except Exception as e:
            return (False, f'get_tts_engine raised: {e}')

        # Clear any stale handshake verdict for this backend so the
        # post-install probe reflects the FRESHLY-LOADED state, not a
        # pre-install cached failure (e.g. from when the backend's
        # packages weren't yet present).
        try:
            invalidate(backend_name)
        except Exception:
            pass

        try:
            result = run_handshake(
                engine, backend_name, lang='en',
                broadcast=False, play_audio=False,
                timeout_s=60,
            )
        except Exception as e:
            return (False, f'run_handshake raised: {e}')

        if not result.ok:
            return (False, f'handshake failed: {result.err}')

        logger.info(
            f"TTS validate OK for {entry.id}: "
            f"{result.n_bytes}B, {result.duration_s:.2f}s"
        )
        return (
            True,
            f'synthesized {result.n_bytes}B, {result.duration_s:.2f}s'
        )


def _levenshtein(a: str, b: str) -> int:
    """Classic iterative Levenshtein edit distance (no external dep).

    Two-row DP, O(len(a) * len(b)) time, O(min(len(a), len(b))) space.
    Used by ``STTLoader.validate`` to measure how much Whisper's
    transcript drifts from the ground-truth phrase we synthesized.  We
    deliberately keep the implementation inline rather than pulling in
    rapidfuzz / python-Levenshtein — the install-time probe runs once
    per STT install, handling a ~40-char phrase, so the native C dep
    would pay its cost (wheel size, multi-OS matrix, cx_Freeze bundle
    bloat) for no measurable win.

    Returns the minimum number of single-character insertions,
    deletions, or substitutions to turn ``a`` into ``b``.
    """
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    # Ensure `a` is the shorter string so the inner row is smaller.
    if len(a) > len(b):
        a, b = b, a
    prev = list(range(len(a) + 1))
    for j, cb in enumerate(b, 1):
        curr = [j] + [0] * len(a)
        for i, ca in enumerate(a, 1):
            cost = 0 if ca == cb else 1
            curr[i] = min(
                curr[i - 1] + 1,      # insertion
                prev[i] + 1,          # deletion
                prev[i - 1] + cost,   # substitution
            )
        prev = curr
    return prev[-1]


class STTLoader(ModelLoader):
    """Loader for STT models (faster-whisper, lazy-loaded on first use)."""

    def download(self, entry: ModelEntry) -> bool:
        """Install faster-whisper + CUDA torch if needed, then fetch the
        model's weights.  True only when the weights are on disk.  A row
        whose backend is no engine whisper_tool runs
        (whisper_tool.STT_ENGINE_IMPORTS), or that names an engine but none
        of its models, answers False and installs nothing."""
        try:
            from integrations.service_tools.whisper_tool import (
                _CATALOG_ID_TO_FASTER_WHISPER_SIZE,
                _CATALOG_ID_TO_SHERPA,
                STT_ENGINE_IMPORTS,
                fetch_faster_whisper,
            )

            # This answered True for every row that is not a Whisper size, so
            # a Hugging Face repo installed from Model Management read as
            # downloaded with nothing of it on disk (design hf_any_model_1208
            # step B, review MUST 7).  The row's backend names the engine
            # that runs it (owner 2026-12-08: "whisper is not the only STT");
            # hub/install writes 'torch'.  Sherpa rows still answer True below.
            if entry.backend not in STT_ENGINE_IMPORTS:
                logger.warning(
                    "STT download: %s (backend %r) has no runner here (not a "
                    "faster-whisper size or a sherpa-onnx model); nothing is "
                    "installed or fetched", entry.id, entry.backend)
                return False
            # A row that names an engine but no model of it (one written by
            # hand through POST /api/admin/models) has nothing to fetch: it
            # is refused here, before anything is installed, as the check by
            # id refused it before the backend check.
            size = _CATALOG_ID_TO_FASTER_WHISPER_SIZE.get(entry.id)
            if size is None and entry.id not in _CATALOG_ID_TO_SHERPA:
                logger.warning(
                    "STT download: %s (backend %r) is not a faster-whisper "
                    "size or a sherpa-onnx model; nothing is installed or "
                    "fetched", entry.id, entry.backend)
                return False
            from integrations.service_tools.model_catalog import backend_requires_torch

            from tts.package_installer import has_nvidia_gpu, install_gpu_torch, is_cuda_torch
            # Ensure CUDA torch is available — but ONLY for engines whose runtime
            # actually IS torch.  A sherpa-onnx entry (backend='onnx') runs on
            # ONNX Runtime and never imports torch; it used to block here on a
            # 221s multi-GB install, and worse, `return False` below reported the
            # model UNDOWNLOADABLE when that unrelated install failed.
            if not backend_requires_torch(entry.backend):
                logger.info(
                    "STT download: %s uses backend=%r — skipping CUDA torch "
                    "(its runtime does not use torch)", entry.id, entry.backend)
            elif has_nvidia_gpu() and not is_cuda_torch():
                logger.info("STT download: installing CUDA torch for faster-whisper")
                ok, msg = install_gpu_torch()
                if not ok:
                    logger.warning(f"CUDA torch install failed: {msg}")
                    return False
            # Install faster-whisper itself
            import importlib.util
            if importlib.util.find_spec('faster_whisper') is None:
                import subprocess
                import sys
                logger.info("STT download: installing faster-whisper")
                _kw = dict(capture_output=True, text=True, timeout=300)
                if sys.platform == 'win32':
                    _kw['creationflags'] = subprocess.CREATE_NO_WINDOW
                result = subprocess.run(
                    [sys.executable, '-m', 'pip', 'install', 'faster-whisper', '--quiet'],
                    **_kw)
                if result.returncode != 0:
                    logger.warning(f"faster-whisper install failed: {result.stderr[:200]}")
                    return False
            logger.info("STT dependencies ready (faster-whisper + CUDA torch)")
            # The weights themselves.  This step used to end at the line
            # above: "Download complete, 100%" with no model fetched
            # (measured 2026-11-29, stt-faster-whisper-large, five seconds,
            # only 'base' and 'small' on disk).  HARTOS's one fetch of a
            # faster-whisper repo answers from the cache, so "complete"
            # means the weights are on disk.  A sherpa-onnx model is fetched by
            # HARTOS on first use, as before.
            if size is None:
                return True
            if not fetch_faster_whisper(size):
                logger.error("STT download: faster-whisper '%s' is not on "
                             "disk after its fetch", size)
                return False
            logger.info("STT download: faster-whisper '%s' is on disk", size)
            return True
        except Exception as e:
            logger.error(f"STT download failed: {e}")
            return False

    def load(self, entry: ModelEntry, run_mode: str) -> bool:
        """Propagate user-selected model size to the STT subprocess worker.

        Sets HEVOLVE_STT_MODEL_SIZE so the next-spawned subprocess picks
        up the right model (faster-whisper reads this env var in its
        _get_faster_whisper_model helper). If a worker is already running
        with a different size, stop it so the next transcribe call
        respawns with the new selection.
        """
        import os
        try:
            from integrations.service_tools.whisper_tool import (
                _CATALOG_ID_TO_FASTER_WHISPER_SIZE,
                _stt_tool,
            )
        except ImportError:
            logger.warning("STT load: whisper_tool not importable")
            entry.loaded = False
            return False

        size = _CATALOG_ID_TO_FASTER_WHISPER_SIZE.get(entry.id)
        if size:
            os.environ['HEVOLVE_STT_MODEL_SIZE'] = size
            logger.info(f"STT model size set to '{size}' (from {entry.id})")
            # If a worker is already running with a different size, stop
            # it so the next call respawns with the new selection.
            if _stt_tool.is_alive():
                logger.info("STT worker alive with old size — stopping for respawn")
                _stt_tool.stop()

        # Sync idle_timeout from the catalog entry so admin-UI edits
        # take effect on this instance.
        idle_s = getattr(entry, 'idle_timeout_s', None)
        if idle_s is not None and hasattr(_stt_tool, 'set_idle_timeout'):
            try:
                _stt_tool.set_idle_timeout(float(idle_s))
            except Exception:
                pass

        entry.loaded = True
        entry.device = 'cuda' if run_mode == 'gpu' else 'cpu'
        entry.error = None
        entry._lazy_stt = True  # model lazy-loads on first transcribe
        logger.info(f"STT model {entry.id} ready (lazy on first use)")
        return True

    def unload(self, entry: ModelEntry) -> None:
        """Stop the STT subprocess worker and free memory."""
        try:
            from integrations.service_tools.whisper_tool import unload_whisper
            unload_whisper()
            entry.loaded = False
            entry.device = None
            entry.error = None
        except Exception as e:
            logger.warning(f"STT unload failed: {e}")
            entry.error = str(e)

    def is_loaded(self, entry: ModelEntry) -> bool:
        """True only for the row the live speech worker holds.

        This used to answer "is the worker alive" for every speech row, so
        a reconcile while speech ran marked all of them loaded.  A loaded
        row always fits and scores first, so the chooser then picked
        large-v3 with no room for it, and since HARTOS db25bf748 that pick
        is fetched in the background: an unasked 3.1 GB download
        (review rv_sttfetch, 2026-11-29).  The worker holds one
        faster-whisper size (whisper_tool._stt_worker_size); a row that is
        not a faster-whisper size is never the one it holds.
        """
        try:
            from integrations.service_tools import whisper_tool
        except ImportError:
            return False
        if not whisper_tool._stt_tool.is_alive():
            return False
        size = whisper_tool._CATALOG_ID_TO_FASTER_WHISPER_SIZE.get(entry.id)
        return size is not None and size == whisper_tool._stt_worker_size

    def is_downloaded(self, entry: ModelEntry) -> bool:
        """True when THIS row's model is on disk and its engine imports.

        The catalog's downloaded flag is the one answer to "which speech
        model is here" (owner 2026-11-24, single source of truth).  It used
        to be "faster_whisper is importable" for every row, so sizes never
        fetched read as present.  The files are checked by whisper_tool's
        own two checks, the ones it loads models through: the HF cache for
        a faster-whisper size, the extracted folder for a sherpa-onnx model.
        """
        try:
            import importlib.util

            from integrations.service_tools import whisper_tool as wt
            size = wt._CATALOG_ID_TO_FASTER_WHISPER_SIZE.get(entry.id)
            if size:
                return (importlib.util.find_spec('faster_whisper') is not None
                        and wt._faster_whisper_model_cached(size))
            key = wt._CATALOG_ID_TO_SHERPA.get(entry.id)
            if key:
                return (importlib.util.find_spec('sherpa_onnx') is not None
                        and wt._sherpa_model_cached(key))
            return False
        except Exception:
            logger.debug("STTLoader.is_downloaded(%s) failed",
                         getattr(entry, 'id', '?'), exc_info=True)
            return False

    def validate(self, entry: ModelEntry) -> tuple:
        """Round-trip probe: speak a known phrase, transcribe it with the
        row's own runner, and require the transcript to match.

        This is the L1.3 capability gate, and the check hub/install reads
        before it marks a row ``install_validated`` and announces it to the
        hive (main.py admin_models_hub_install).  The phrase is the English
        greeting, ``core.constants.GREETINGS[GREETING_FALLBACK_LANG]``: the
        SAME phrase L1.2 and the first-run handshake use, one source of truth
        for "what counts as a probe phrase".  The installed voice speaks it,
        ``whisper_transcribe`` transcribes it, and the transcript's
        Levenshtein distance from the phrase must be at most 40% of the
        longer string's length.  (When a non-English row can reach this
        check, its phrase comes from the voice handshake's picker,
        tts_handshake._pick_greeting, not a copy here.)

        The row's own runner: only a row whose backend is an engine
        whisper_tool runs (whisper_tool.STT_ENGINE_IMPORTS: faster-whisper or
        sherpa-onnx) has one, and both run through ``whisper_transcribe``.
        Any other row answers (False, 'no runner:
        ...') before anything is spoken.  Every row used to be transcribed
        through Whisper here, so a Hugging Face repo nothing on this
        computer runs was "validated" and announced (design
        hf_any_model_1208 step B, review MUST 7).

        Why 40% and not zero?  Whisper normalises punctuation, drops
        sentence-final question marks, and occasionally mis-hears
        "Nunba" (novel word, not in its training corpus) as "Nomba" or
        "Namba".  The bar is "the transcript is recognisably the same
        sentence", not "byte-identical" — the latter would false-fail
        on working installs and dilute the signal.

        TTS dependency — soft-pass policy:
            If the TTS engine is unavailable or synthesis fails, we
            return ``(True, 'soft-pass: no TTS available...')`` rather
            than ``(False, ...)``.  STT install-validation must not
            fail just because TTS isn't installed yet — that would
            couple two independent checkpoints and block a perfectly
            working Whisper install whenever the user picks
            whisper-before-piper in the admin UI.  L1.2 is responsible
            for catching TTS regressions; L1.3 is responsible for
            catching STT regressions.  Keep them orthogonal.  The
            no-runner refusal comes first, so a soft pass is only ever
            given to a row that does run here.

        Returns:
            (True,  'round-trip Lev=D/L (ratio X.XX): "<transcript>"') on pass
            (True,  'soft-pass: ...') when TTS is genuinely unavailable
            (False, reason) otherwise: no runner, a transcribe error, an
            empty or far-off transcript
        """
        import json
        import os
        import string
        import tempfile

        # 1. Ground-truth phrase, the English greeting: shared source of
        # truth with L1.2.
        try:
            from core.constants import GREETING_FALLBACK_LANG, GREETINGS
        except ImportError as e:
            return (False, f'core.constants import failed: {e}')
        lang = GREETING_FALLBACK_LANG
        expected = GREETINGS.get(lang)
        if not expected:
            return (False, f'GREETINGS[{lang!r}] missing from core.constants')

        # 2. The row's own runner, through the canonical subprocess-isolated
        # transcribe.  A row with none is not validated by Whisper.
        try:
            from integrations.service_tools.whisper_tool import (
                STT_ENGINE_IMPORTS,
                whisper_transcribe,
            )
            runs_here = entry.backend in STT_ENGINE_IMPORTS
        except ImportError as e:
            return (False, f'whisper_transcribe import failed: {e}')
        if not runs_here:
            return (False, f'no runner: {entry.id} is not a faster-whisper size '
                           'or a sherpa-onnx model, so nothing on this computer '
                           'turns speech into text with it yet')

        # 3. TTS entry point — used to produce the probe WAV.  Soft-pass
        # if TTS isn't available: STT health must not be coupled to TTS
        # install ordering.
        try:
            from tts.tts_engine import get_tts_engine
        except ImportError as e:
            return (True, f'soft-pass: TTS module unavailable ({e})')
        try:
            engine = get_tts_engine()
        except Exception as e:
            return (True, f'soft-pass: get_tts_engine raised ({e})')

        # 4. Allocate a tempfile for the synthesised WAV.  We manage it
        # ourselves (rather than reusing HandshakeResult.audio_path) so
        # the STT probe is decoupled from the handshake cache — a stale
        # cached (backend, lang) entry from a prior TTS probe mustn't
        # determine whether STT validates.
        tmp_fd, wav_path = tempfile.mkstemp(
            suffix='.wav', prefix=f'stt_validate_{entry.id}_'
        )
        os.close(tmp_fd)
        try:
            try:
                synth_path = engine.synthesize(
                    expected, wav_path, language=lang
                )
            except Exception as e:
                return (True, f'soft-pass: synthesize raised ({e})')
            if not synth_path or not os.path.exists(synth_path):
                return (True, 'soft-pass: synthesize returned no audio')

            # 5. Transcribe.  whisper_transcribe returns JSON; on error
            # it embeds an 'error' key.
            try:
                raw = whisper_transcribe(synth_path, language=lang)
            except Exception as e:
                return (False, f'whisper_transcribe raised: {e}')
            try:
                payload = json.loads(raw) if isinstance(raw, str) else raw
            except (ValueError, TypeError) as e:
                return (False, f'transcript not JSON: {e}')
            if not isinstance(payload, dict):
                return (False, f'transcript shape unexpected: {type(payload).__name__}')
            if 'error' in payload:
                return (False, f'transcribe failed: {payload["error"]}')
            actual = (payload.get('text') or '').strip()
            if not actual:
                return (False, 'empty transcript')

            # 6. Normalise both strings (lowercase + strip punctuation)
            # then compute edit-distance ratio.
            trans = str.maketrans('', '', string.punctuation)
            exp_norm = expected.lower().translate(trans).strip()
            act_norm = actual.lower().translate(trans).strip()
            dist = _levenshtein(exp_norm, act_norm)
            denom = max(len(exp_norm), len(act_norm), 1)
            ratio = dist / denom
            MAX_RATIO = 0.4

            summary = (
                f'round-trip Lev={dist}/{denom} (ratio {ratio:.2f}): "{actual}"'
            )
            if ratio > MAX_RATIO:
                logger.warning(f"STT validate FAIL for {entry.id}: {summary}")
                return (False, summary)
            logger.info(f"STT validate OK for {entry.id}: {summary}")
            return (True, summary)
        finally:
            try:
                if os.path.exists(wav_path):
                    os.unlink(wav_path)
            except OSError:
                pass


class VLMLoader(ModelLoader):
    """Loader for VLM models (MiniCPM sidecar).

    VisionService owns the MiniCPM subprocess + WS server + description
    loop. It's a runtime singleton managed by hart_intelligence_entry
    (standalone mode) or by Nunba's __main__ (bundled mode). This loader
    resolves the singleton, calls .start()/.stop() on it, and reflects
    the running state on the catalog entry.
    """

    def _get_service(self):
        """Return the VisionService singleton. Creates a fresh instance
        and stashes it as the canonical one if none exists yet — matches
        hart_intelligence_entry.get_vision_service() lookup order so
        both loader and runtime see the same object."""
        try:
            import hart_intelligence_entry as _hie
            from integrations.vision.vision_service import VisionService
        except ImportError as e:
            logger.error(f"VLM imports failed: {e}")
            return None

        svc = _hie.get_vision_service()
        if svc is None:
            svc = VisionService()
            # Mirror to all 3 storage locations (HARTOS _hie, Nunba
            # __main__, chatbot_routes cache) via the canonical writer
            # so crash-recovery doesn't leave the cache + __main__
            # holding a dead instance while _hie has the live one.
            try:
                from routes import chatbot_routes as _cb_routes
                _cb_routes._set_vision_service(svc)
            except Exception:
                # Fallback to old single-location write if chatbot_routes
                # isn't importable for some reason (e.g. test harness).
                _hie._vision_service = svc
        return svc

    #: The row that IS the 0.8B caption server (HARTOS populate_vlm_catalog): its load and
    #: unload start and stop that server (LlamaConfig.start/stop_caption_server), and it is
    #: loaded exactly while the server serves.  The camera pipeline (VisionService) is not
    #: this row's process: unloading the row used to stop VisionService and leave the
    #: server up (2026-11-29 15:57 IST), so a swap of this row freed nothing.
    CAPTION_ROW = 'vlm-qwen08b'

    def unload_stops_only_this_row(self, entry: ModelEntry) -> bool:
        """The caption row's unload stops its server on its port and nothing else (the camera
        pipeline keeps running), so HARTOS's lifecycle may unload that row through this loader
        (model_lifecycle._do_unload, design 1125 M5): a swap of it then frees its VRAM.  Any other
        vlm row's unload stops VisionService, which is not one row's process."""
        return entry.id == self.CAPTION_ROW

    @staticmethod
    def _caption_port() -> int:
        from llama.llama_config import LlamaConfig
        return LlamaConfig._caption_server_port()

    def load(self, entry: ModelEntry, run_mode: str) -> bool:
        if entry.id == self.CAPTION_ROW:
            return self._load_caption_server(entry, run_mode)
        svc = self._get_service()
        if svc is None:
            entry.loaded = False
            entry.error = 'VisionService unavailable'
            return False
        try:
            # run_mode 'gpu' → full (MiniCPM), 'cpu'/'cpu_offload' → lite
            mode = 'full' if run_mode == 'gpu' else 'lite'
            svc.start(mode=mode)
            entry.loaded = True
            entry.device = 'cuda' if mode == 'full' else 'cpu'
            entry.error = None
            logger.info(f"VLM started in {mode} mode (entry.device={entry.device})")
            return True
        except Exception as e:
            logger.error(f"VLM start failed: {e}")
            entry.loaded = False
            entry.error = str(e)
            return False

    def _load_caption_server(self, entry: ModelEntry, run_mode: str = 'gpu') -> bool:
        """Start the 0.8B caption server on its port (idempotent: a serving server is
        reused).  The camera pipeline is started too when it is not running, as a load
        of this row always did (its backend then uses the server).

        start_caption_server has no CPU mode: where it puts the layers on the GPU (the
        same condition its command line uses), a fit that said "not on the GPU" is a
        refusal, not a start that squeezes the main model off the GPU."""
        from llama.llama_config import LlamaConfig
        try:
            cfg = LlamaConfig()
            # The installer learns what its binary supports only when it looks for it
            # (is_installed -> find_llama_server); on a fresh LlamaConfig the flag reads False on
            # every machine, so the refusal below never fired (net-diff review R1 of a7755205).
            # Asked to look first, as _chat_model_goes_to_gpu does.
            try:
                cfg.installer.is_installed()
            except Exception:
                logger.debug("caption server placement not read", exc_info=True)
            on_gpu = bool(cfg.config.get('use_gpu', True)
                          and getattr(cfg.installer, 'binary_supports_gpu', False)
                          and getattr(cfg.installer, 'gpu_available', None) == 'cuda')
            if on_gpu and run_mode != 'gpu' and not self.is_loaded(entry):
                entry.loaded = False
                entry.error = 'No GPU room for the caption server'
                logger.info(f"Caption server not started: no GPU room ({run_mode})")
                return False
            ok = cfg.start_caption_server(port=self._caption_port())
        except Exception as e:
            logger.error(f"Caption server start failed: {e}")
            ok = False
        if not ok:
            entry.loaded = False
            entry.error = entry.error or 'Caption server did not start'
            return False
        entry.loaded = True
        entry.error = None
        svc = self._get_service()
        if svc is not None and not getattr(svc, '_running', False):
            try:
                svc.start(mode='lite')
            except Exception as e:
                logger.warning(f"Caption server up; the camera pipeline did not start: {e}")
        logger.info(f"Caption server loaded ({entry.id}, port {self._caption_port()})")
        return True

    def unload(self, entry: ModelEntry) -> None:
        if entry.id == self.CAPTION_ROW:
            # Only the server: the camera pipeline keeps taking frames, and its next
            # caption asks for this row again through the orchestrator.
            from llama.llama_config import LlamaConfig
            try:
                LlamaConfig().stop_caption_server(port=self._caption_port())
            except Exception as e:
                logger.warning(f"Caption server stop failed: {e}")
            # Unloaded only once the server no longer answers: a stop that could
            # not act (macOS without root cannot read the socket table; another
            # user's process) must not mark the row unloaded while :8081 serves,
            # the 15:57 symptom again (review rv_capstop nit 3).
            if self.is_loaded(entry):
                entry.error = 'Caption server is still serving after the stop'
                logger.warning(f"Caption server still serving after the stop ({entry.id})")
                return False    # ModelOrchestrator.unload keeps the row loaded
            entry.loaded = False
            entry.error = None
            logger.info(f"Caption server unloaded ({entry.id})")
            return True
        svc = self._get_service()
        if svc is None:
            entry.loaded = False
            return
        try:
            svc.stop()
            entry.loaded = False
            entry.device = None
            entry.error = None
            logger.info(f"VLM stopped ({entry.id})")
        except Exception as e:
            logger.warning(f"VLM stop failed: {e}")
            entry.error = str(e)

    def is_loaded(self, entry: ModelEntry) -> bool:
        """Live probe: is the VisionService actually running?

        Side-effect-free: reads any already-imported module's attribute
        directly via ``sys.modules``.  We MUST NOT do
        ``import hart_intelligence_entry`` here — that import is expensive
        on the boot critical path: ~5-15s for the langchain_classic /
        bs4 / PIL / numpy / aiohttp / waitress module-level tail at
        ``hart_intelligence_entry.py:216-409``.  (The earlier 21s Redis
        ping in ``security/__init__.py`` was fixed by moving the
        ``redis.ping()`` into ``JWTManager.__init__`` and
        ``RedisRateLimiter.__init__`` — instantiation-time only — but
        the langchain_classic tail still makes the import too heavy
        for a probe path that should be O(microseconds).)

        The intent of a probe is read-only.  We also avoid calling
        ``integrations.vision.get_vision_service()`` because it
        lazy-instantiates the service.  We only return True when a
        VisionService has *already* been created and is marked running.

        The caption row (CAPTION_ROW) is loaded exactly while its server
        answers /health 200 (HARTOS lightweight_backend._health_ok, the one
        health probe of a local vision server).
        """
        if entry.id == self.CAPTION_ROW:
            try:
                from integrations.vision.lightweight_backend import _health_ok
                return _health_ok(f'http://127.0.0.1:{self._caption_port()}')
            except Exception:
                return False
        # Prefer hart_intelligence_entry's module-level _vision_service
        # if the module is already imported (no fresh import).
        hie = sys.modules.get('hart_intelligence_entry')
        if hie is not None:
            svc = getattr(hie, '_vision_service', None)
            if svc is None:
                # Bundled mode stashes it on __main__.
                main_mod = sys.modules.get('__main__')
                if main_mod is not None:
                    svc = getattr(main_mod, '_vision_service', None)
            if svc is not None:
                return bool(getattr(svc, '_running', False))
        # Fallback: direct singleton in integrations.vision (still no
        # lazy-instantiate — only read existing module-level var).
        vmod = sys.modules.get('integrations.vision')
        if vmod is not None:
            svc = getattr(vmod, '_vision_service_singleton', None)
            if svc is not None:
                return bool(getattr(svc, '_running', False))
        return False

    def validate(self, entry: ModelEntry) -> tuple:
        """Canned VLM probe: describe a 32×32 red JPEG in ≤20 words.

        Proves the full path works end-to-end: catalog entry →
        VisionService → MiniCPM subprocess (or lightweight backend) →
        description string.  A healthy VLM returns non-empty text.

        Deterministic input (solid-red 32×32 JPEG, fixed prompt) so
        repeated install validations give comparable signals.
        Runs in-process, no network egress — respects the privacy
        boundary (no user PII, no telemetry).  Times out at 10s
        (VisionService._describe_frame sets the HTTP timeout itself).
        """
        svc = self._get_service()
        if svc is None:
            return (False, 'VisionService unavailable')
        try:
            import io

            from PIL import Image
            buf = io.BytesIO()
            Image.new('RGB', (32, 32), color=(220, 40, 40)).save(buf, format='JPEG')
            jpeg_bytes = buf.getvalue()
        except Exception as e:
            return (False, f'canned JPEG build failed: {e}')

        try:
            desc = svc._describe_frame(
                '__install_validation__',
                jpeg_bytes,
                prompt='describe this image in 5 words',
            )
        except Exception as e:
            return (False, f'describe_frame raised: {e}')

        if not desc or not str(desc).strip():
            return (False, 'empty description from VLM')
        logger.info(
            f"VLM validate OK for {entry.id}: {str(desc)[:60]!r}"
        )
        return (True, f'caption: {str(desc)[:60]}')


# ── Singleton (shared with HARTOS module) ─────────────────────────
_loaders_registered = False


def _register_loaders(orch: ModelOrchestrator) -> None:
    """Register all Nunba-specific loaders on the orchestrator instance."""
    global _loaders_registered
    if _loaders_registered:
        return
    orch.register_loader(ModelType.LLM, LlamaLoader())
    orch.register_loader(ModelType.TTS, TTSLoader())
    orch.register_loader(ModelType.STT, STTLoader())
    orch.register_loader(ModelType.VLM, VLMLoader())
    _loaders_registered = True


def get_orchestrator() -> ModelOrchestrator:
    """Get or create the global ModelOrchestrator singleton.

    Shares the singleton with HARTOS's model_orchestrator module so that
    both import paths return the same instance.  Registers Nunba-specific
    loaders (LLM, TTS, STT, VLM) on the instance, and on one it builds, the
    loaders HARTOS owns (speaker, phonetic) through HARTOS's
    register_hartos_loaders.
    """
    if _hartos_mod._orchestrator_instance is not None:
        _register_loaders(_hartos_mod._orchestrator_instance)
        return _hartos_mod._orchestrator_instance

    with _hartos_mod._orchestrator_lock:
        if _hartos_mod._orchestrator_instance is None:
            # Use Nunba's get_catalog() which has populators registered
            catalog = get_catalog()
            inst = ModelOrchestrator(catalog=catalog)
            _register_loaders(inst)
            # HARTOS's own get_orchestrator registers these only on a
            # singleton it builds (design 1125 H3).
            _hartos_mod.register_hartos_loaders(inst)
            _hartos_mod._orchestrator_instance = inst
        else:
            _register_loaders(_hartos_mod._orchestrator_instance)
    return _hartos_mod._orchestrator_instance
