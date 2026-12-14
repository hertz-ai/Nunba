"""
Language-Aware AI Bootstrapper — non-blocking model pipeline.

Given a HART language, detects hardware, selects best models for each
subsystem (LLM, TTS, STT, music, video), downloads missing ones, and
starts them — all in a background thread with status polling.

Thin wrapper around model_orchestrator.auto_load() — all selection logic
(compute budget, loaded model preference, language routing) lives in
the orchestrator.  The main model is the exception: once the person has
chosen it, it starts through LlamaConfig.start_server, as every other start
of it does (#323).  This module only adds:
  1. Background threading (non-blocking startup)
  2. Step-by-step status for frontend polling
  3. CUDA torch install for frozen builds (TTS/STT GPU)
  4. WAMP push for real-time progress updates
"""

import logging
import threading
import time
from dataclasses import dataclass, field

from models.catalog import ModelType

logger = logging.getLogger('AIBootstrap')

# ── Priority order per model type ──────────────────────────────────
BOOTSTRAP_ORDER = [ModelType.STT, ModelType.TTS, ModelType.LLM, ModelType.AUDIO_GEN, ModelType.VIDEO_GEN]

ESSENTIAL_TYPES = {ModelType.LLM, ModelType.TTS, ModelType.STT}
OPTIONAL_TYPES = {ModelType.AUDIO_GEN, ModelType.VIDEO_GEN}
#: Types the boot never loads: each loads on its first use.  VIDEO_GEN's best row on a 6 GB+ card is
#: the talking face (avatarforcing_tool sets it up on the first video turn); loading it at boot cost
#: ~4.8 GB commit + 1 GB VRAM on every start, beside the LLM, STT, TTS and the learner, and pushed free
#: commit to 0.4 GB on build #6 (2026-11-27 02:33).  The other VIDEO_GEN rows (ltx2, wan2gp) are reel
#: models their own tools set up on demand.
ON_FIRST_USE_TYPES = {ModelType.VIDEO_GEN}


@dataclass
class BootstrapStep:
    model_type: str
    model_id: str | None = None
    model_name: str = ''
    status: str = 'pending'       # pending | selecting | downloading | loading | ready | skipped | failed
    detail: str = ''
    vram_gb: float = 0.0
    run_mode: str = ''            # gpu | cpu | cpu_offload
    # The selected engine's RUNTIME (ModelEntry.backend: 'torch' | 'onnx' |
    # 'piper' | 'llama.cpp' | ...).  Carried so the CUDA-torch pre-install can
    # ask "does THIS engine need torch?" instead of "is this a TTS/STT model?".
    # Empty => unknown => treated as needing torch (fail safe).
    backend: str = ''


@dataclass
class BootstrapState:
    """Global bootstrap state — polled by frontend."""
    language: str = 'en'
    phase: str = 'idle'           # idle | detecting | planning | running | done
    gpu_name: str = ''
    vram_total_gb: float = 0.0
    vram_free_gb: float = 0.0
    steps: dict[str, BootstrapStep] = field(default_factory=dict)
    error: str | None = None
    started_at: float = 0.0
    finished_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            'language': self.language,
            'phase': self.phase,
            'gpu_name': self.gpu_name,
            'vram_total_gb': round(self.vram_total_gb, 1),
            'vram_free_gb': round(self.vram_free_gb, 1),
            'steps': {
                k: {
                    'model_type': s.model_type,
                    'model_id': s.model_id,
                    'model_name': s.model_name,
                    'status': s.status,
                    'detail': s.detail,
                    'vram_gb': round(s.vram_gb, 1),
                    'run_mode': s.run_mode,
                }
                for k, s in self.steps.items()
            },
            'error': self.error,
            'elapsed_s': round(
                (self.finished_at or time.time()) - self.started_at, 1
            ) if self.started_at else 0,
        }


# ── Singleton state ───────────────────────────────────────────────
_state = BootstrapState()
_lock = threading.Lock()
_thread: threading.Thread | None = None


def get_status() -> dict:
    """Poll current bootstrap status (called by API endpoint).

    When bootstrap is done, refreshes step statuses from the orchestrator
    so the UI always reflects reality.
    """
    with _lock:
        if _state.phase == 'done':
            _refresh_steps_from_orchestrator()
        return _state.to_dict()


# Substrings that mark a step detail as MINUTES-scale rather than seconds-scale.
# `_ensure_cuda_torch` writes pip progress straight into a step's `detail`, so
# these are the strings the user is already being shown elsewhere.
_LONG_RUNNING_MARKERS = ('pip:', 'installing', 'downloading', 'one-time')


def _detail_is_long_running(detail: str) -> bool:
    """True iff this step detail describes a MINUTES-scale operation.

    An install or a model download takes minutes; loading an already-present
    model takes seconds.  Telling those apart is the whole of R3: the chat
    busy-guard promised "a few seconds" while a 221s pip resolve plus a multi-GB
    download was in flight, i.e. wrong by three orders of magnitude.
    """
    d = (detail or '').lower()
    return any(m in d for m in _LONG_RUNNING_MARKERS)


def get_blocking_activity() -> dict | None:
    """What is currently occupying the model, and roughly for how long.

    SINGLE accessor for "why is chat busy?" — the module that owns the bootstrap
    state answers the question, so the chat route does not have to guess a
    duration.  Returns None when nothing is mid-flight (normal busy path
    applies), else::

        {'detail': str,          # human-readable, already user-facing copy
         'model_type': str,
         'long_running': bool,   # minutes, not seconds
         'retry_after_s': int}   # derived, never asserted

    Never raises: a bad/missing state must not break a chat turn.
    """
    try:
        with _lock:
            steps = dict(_state.steps or {})
        for model_type, step in steps.items():
            if getattr(step, 'status', '') not in ('loading', 'downloading'):
                continue
            detail = getattr(step, 'detail', '') or ''
            long_running = _detail_is_long_running(detail)
            return {
                'detail': detail,
                'model_type': model_type,
                'long_running': long_running,
                # 90s for an install/download, 10s for a load.  Still an
                # estimate, but one derived from what is actually happening
                # rather than a constant that was wrong by 240x.
                'retry_after_s': 90 if long_running else 10,
            }
    except Exception:
        pass
    return None


def _chosen_main_model():
    """The person's saved main model (its MODEL_PRESETS entry), or None at
    first run, when no choice is made yet and the orchestrator picks: the
    rule diagnose reads (LlamaConfig._model_choice, #323)."""
    from llama.llama_config import LlamaConfig
    from llama.llama_installer import MODEL_PRESETS
    idx = LlamaConfig()._model_choice()
    return None if idx is None else MODEL_PRESETS[idx]


def _create_plan(language: str, gpu_info: dict) -> dict:
    """Build the per-model-type bootstrap plan for ``language``.

    Pure-ish function (calls ``get_orchestrator()``, otherwise no side
    effects): returns ``{ModelType: BootstrapStep}``.  Extracted from
    ``_bootstrap_worker`` so it can be unit-tested in isolation — the
    worker then just uses the returned plan to drive execution.

    For each model_type in BOOTSTRAP_ORDER:
      - Optional types (VLM, AUDIO_GEN, VIDEO_GEN) with <6GB free VRAM
        are marked skipped up-front (avoids probing hardware we know
        won't accommodate them).
      - TTS / LLM / STT are language-routed via orchestrator.select_best;
        other types (VLM, AUDIO_GEN, VIDEO_GEN) don't filter by language.
      - If an entry is already loaded, status='ready' + device captured.
        Otherwise status='selecting' pending execution.
      - No compatible model → status='skipped'.
    """
    try:
        from models.orchestrator import get_orchestrator
    except ImportError:
        # Orchestrator module absent entirely — same outcome as it being
        # present but uninitialised, so fall through to the no-plan result
        # below rather than propagating.  Without this the bare import
        # raised ModuleNotFoundError and never reached the `orch is None`
        # guard two lines down, which is the case it exists to cover.
        return {}
    orch = get_orchestrator()
    if orch is None:
        return {}

    plan = {}
    for model_type in BOOTSTRAP_ORDER:
        step = BootstrapStep(model_type=model_type)

        # Loaded on first use, never at boot
        if model_type in ON_FIRST_USE_TYPES:
            step.status = 'skipped'
            step.detail = 'Loads on first use'
            plan[model_type] = step
            continue

        # Skip optional types with low VRAM
        if model_type in OPTIONAL_TYPES and gpu_info.get('free_gb', 0) < 6.0:
            step.status = 'skipped'
            step.detail = 'Insufficient VRAM for optional model'
            plan[model_type] = step
            continue

        lang = language if model_type in (ModelType.TTS, ModelType.LLM, ModelType.STT) else None
        # The main model's line names the saved choice, the model the step
        # starts, by the row notify_loaded marks when it serves; select_best
        # only at first run (#323, rv_7b8d F-A: the card said "Selected:
        # Qwen3.5-2B VL" while the 4B was the choice).
        chosen = _chosen_main_model() if model_type == ModelType.LLM else None
        entry = (orch._find_entry_by_name(model_type, chosen.display_name) if chosen
                 else orch.select_best(model_type, language=lang))

        if entry:
            step.model_id = entry.id
            step.model_name = entry.name
            step.backend = entry.backend or ''
            step.vram_gb = entry.vram_gb
            if entry.loaded:
                step.status = 'ready'
                step.detail = _already_running(entry)
                step.run_mode = entry.device
            else:
                step.status = 'selecting'
                step.detail = f'Selected: {entry.name}'
        else:
            step.status = 'skipped'
            step.detail = 'No compatible model found'

        plan[model_type] = step
    return plan


def _loaded_entries(orch, model_type: str) -> list:
    """Every catalog entry of `model_type` the orchestrator has loaded.

    The one lookup for "what is already running" -- the status refresh and
    the bootstrap worker both ask it.  Built on the catalog's own accessor
    (`ModelCatalog.list_by_type`, entries kept in `_entries`); the orchestrator
    has no `get_loaded`.  Never raises, but a lookup that failed is logged: an
    empty answer from a broken lookup reads as "nothing is running" and the
    card then says "Load failed" for a model that is serving chat.
    """
    try:
        return [e for e in orch._catalog.list_by_type(model_type) if e.loaded]
    except Exception:
        logger.warning("bootstrap: could not look up loaded %s models",
                       model_type, exc_info=True)
        return []


def _already_running(entry) -> str:
    """The card text for a step whose model is already loaded."""
    return f'Already running: {entry.name} ({entry.device})'


def _loaded_entry(orch, model_type: str, model_id: str | None = None):
    """The loaded entry of `model_type` (that exact model when `model_id` is
    given), or None."""
    for ent in _loaded_entries(orch, model_type):
        if model_id is None or getattr(ent, 'id', None) == model_id:
            return ent
    return None


def _serving_entry(orch, model_type: str, planned_id: str | None):
    """A loaded model that already does this step's job, or None.

    The planned model running counts for every type.  For the LLM any loaded
    model counts too: whichever LLM is resident answers chat.  A different
    TTS/STT does not, because it can be the wrong language for the user.

    Measured 2026-10-21 on the installed app: the boot auto-start loaded the
    planned llm-qwen3.5-2b while this step was waiting; auto_load then found
    no model that fits the RAM left after it ("154MB budget"), returned None,
    and the card showed "Load failed (insufficient resources?)" while chat
    answered normally.
    """
    entry = _loaded_entry(orch, model_type, planned_id) if planned_id else None
    if entry is None and model_type == ModelType.LLM:
        entry = _loaded_entry(orch, model_type)
    return entry


def _refresh_steps_from_orchestrator() -> None:
    """Update step statuses from the live orchestrator (called under _lock)."""
    try:
        from models.orchestrator import get_orchestrator
        orch = get_orchestrator()
        for model_type, step in _state.steps.items():
            entry = _loaded_entry(orch, model_type)
            if entry:
                step.model_id = entry.id
                step.model_name = entry.name
                step.backend = entry.backend or ''
                step.status = 'ready'
                step.run_mode = entry.device or 'cpu'
                step.detail = f'{entry.name} ({entry.device})'
                step.vram_gb = entry.vram_gb
    except Exception:
        pass


def start_bootstrap(language: str = 'en') -> dict:
    """Kick off the bootstrap pipeline in a background thread.

    Returns immediately with the initial plan. Frontend polls
    /api/ai/bootstrap/status for progress.
    """
    global _thread, _state

    with _lock:
        if _state.phase == 'running':
            return _state.to_dict()

        _state = BootstrapState(
            language=language,
            phase='detecting',
            started_at=time.time(),
        )

    # Persist language for TTS warm-up on next startup.  ONE writer for
    # hart_language.json: core.user_lang.set_preferred_lang (validates,
    # writes atomically, fires the on_lang_change bus — the draft-eviction
    # subscriber matters here, since bootstrap is about to load TTS for
    # this language).  This block was an inline open(..., 'w') that did
    # none of the three, and had NEVER once run: it used os/json without
    # importing them, and the bare except swallowed the NameError on
    # every bootstrap start (#727).
    # The language comes from the page's saved language (localStorage
    # hart_language, posted on every desktop page load), the client's, so it
    # only fills a device with no language and speech is not heard in it
    # (from_client; owner 2026-12-08, "browser language isn't a speech pref").
    try:
        from core.user_lang import set_preferred_lang
        set_preferred_lang(language, from_client=True)
    except Exception:
        logger.warning(
            "bootstrap: language persist failed — bootstrap continues, "
            "only the next-boot language hint is lost", exc_info=True)

    _thread = threading.Thread(
        target=_bootstrap_worker,
        args=(language,),
        daemon=True,
        name='ai-bootstrap',
    )
    _thread.start()

    # Give detection a moment so first poll has GPU info
    time.sleep(1.0)
    with _lock:
        return _state.to_dict()


def _bootstrap_worker(language: str) -> None:
    """Background worker — delegates to orchestrator for all model logic."""
    global _state
    try:
        # Resolve the orchestrator singleton ONCE up front.  Phase 3
        # below dispatches via ``orch.auto_load(...)``; without this
        # binding the call site raised ``NameError: name 'orch' is not
        # defined`` and the auto-setup chat bubble showed up as
        # ``Load error: name 'orch' is not defined`` for STT (and would
        # have for every other model_type in BOOTSTRAP_ORDER).  Lazy
        # import keeps cx_Freeze degraded-mode boot tolerant: if
        # models.orchestrator can't be imported we let the outer except
        # turn the whole bootstrap into a single 'done' with error
        # rather than NameError-ing per-step.
        from models.orchestrator import get_orchestrator
        orch = get_orchestrator()

        # ── Phase 1: Detect hardware (via orchestrator's vram_manager) ──
        _update(phase='detecting')
        gpu_info = _detect_hardware()
        _update(
            gpu_name=gpu_info.get('name') or 'CPU only',
            vram_total_gb=gpu_info.get('total_gb', 0),
            vram_free_gb=gpu_info.get('free_gb', 0),
        )

        # ── Phase 2: Plan — ask orchestrator what it would select ──
        _update(phase='planning')
        plan = _create_plan(language, gpu_info)

        with _lock:
            _state.steps = plan

        # ── Phase 3: Execute — auto_load handles download + load ──
        _update(phase='running')

        for model_type in BOOTSTRAP_ORDER:
            step = plan.get(model_type)
            if not step or step.status in ('skipped', 'failed', 'ready'):
                continue

            # Ensure CUDA torch for GPU TTS/STT in frozen builds — but keyed on
            # the selected ENGINE'S RUNTIME, not on the model type.
            #
            # R1, measured live 2026-08-11: this used to read
            # `model_type in (TTS, STT) and cuda_available`, so Moonshine Base
            # (sherpa-onnx, ONNX Runtime, never imports torch) blocked here for
            # 221s of pip resolution plus a multi-GB CUDA download before it
            # could start.  "Do I have a GPU?" was being answered by *can I
            # import torch* — the wrong artifact for an ONNX engine.
            #
            # backend_requires_torch() is the ONE predicate (shared with
            # STTLoader.download) and fails safe: an unknown/empty backend still
            # installs, so no engine can lose a dependency it needs.
            from integrations.service_tools.model_catalog import backend_requires_torch
            if (gpu_info.get('cuda_available', False)
                    and model_type in (ModelType.TTS, ModelType.STT)
                    and backend_requires_torch(step.backend)):
                _ensure_cuda_torch(model_type)
            elif model_type in (ModelType.TTS, ModelType.STT):
                logger.info(
                    "Skipping CUDA torch for %s (backend=%r, cuda=%s) — its "
                    "runtime does not require torch",
                    step.model_name or model_type, step.backend,
                    gpu_info.get('cuda_available', False))

            # Planned while not yet loaded, loaded since (the boot auto-start
            # runs alongside this worker): nothing to do.
            running = _serving_entry(orch, model_type, step.model_id)
            if running is not None:
                _update_step(model_type, status='ready',
                             detail=_already_running(running),
                             run_mode=running.device)
                continue

            # Let orchestrator handle everything: download + load + VRAM + lifecycle
            _update_step(model_type, status='loading', detail=f'Starting {step.model_name}...')
            try:
                lang = language if model_type in (ModelType.TTS, ModelType.LLM, ModelType.STT) else None
                started = False
                if model_type == ModelType.LLM and _chosen_main_model() is not None:
                    # The saved choice starts, as main.py's boot, app.py's cold
                    # boot and the chat start it (LlamaConfig.start_server: one
                    # place decides the main model).  auto_load picked by free
                    # VRAM and LlamaLoader.load saved that pick as the choice:
                    # llm-qwen3.5-2b-vl at 1.87 GB free while the 4B served
                    # (live 12-02 11:04:23, #323 rv_7b8d F-A).  At first run,
                    # no choice yet, auto_load picks.
                    from llama.llama_config import LlamaConfig
                    started = LlamaConfig().start_server()
                    result = _serving_entry(orch, model_type, step.model_id) if started else None
                else:
                    result = orch.auto_load(model_type, language=lang)
                # auto_load sizes against what is free NOW, so a model that got
                # loaded meanwhile leaves "no room" for itself: it returns None
                # while the job is already done.
                running = None if result else _serving_entry(orch, model_type, step.model_id)

                if result:
                    _update_step(model_type, status='ready',
                                 detail=f'Running on {result.device}',
                                 run_mode=result.device)
                    _refresh_vram()
                elif running is not None:
                    _update_step(model_type, status='ready',
                                 detail=_already_running(running),
                                 run_mode=running.device)
                elif started:
                    # start_server's answer is the step's: it serves, and no
                    # row says so yet (a server found still loading, or the
                    # start another caller made).
                    _update_step(model_type, status='ready',
                                 detail=f'Running {step.model_name}')
                elif model_type in OPTIONAL_TYPES:
                    _update_step(model_type, status='skipped',
                                 detail='Could not load (optional)')
                else:
                    _update_step(model_type, status='failed',
                                 detail='Load failed (insufficient resources?)')
            except Exception as e:
                _update_step(model_type, status='failed',
                             detail=f'Load error: {e}')

        _update(phase='done', finished_at=time.time())

    except Exception as e:
        logger.exception(f"Bootstrap failed: {e}")
        _update(phase='done', error=str(e), finished_at=time.time())


def _ensure_cuda_torch(model_type: str) -> None:
    """Install CUDA torch if needed (frozen build ships CPU-only stub)."""
    try:
        from tts.package_installer import has_nvidia_gpu, install_gpu_torch, is_cuda_torch
        if not is_cuda_torch() and has_nvidia_gpu():
            _update_step(model_type, status='loading',
                         detail='Installing CUDA PyTorch (one-time ~2.5GB)...')
            def _progress(msg):
                _update_step(model_type, detail=msg)
            ok, msg = install_gpu_torch(progress_cb=_progress)
            if not ok:
                logger.warning(f"CUDA torch install failed: {msg}")
    except Exception as e:
        logger.warning(f"CUDA torch check skipped: {e}")


def _update(**kwargs) -> None:
    with _lock:
        for k, v in kwargs.items():
            setattr(_state, k, v)


def _detect_hardware() -> dict:
    """Use vram_manager to detect GPU."""
    try:
        from integrations.service_tools.vram_manager import vram_manager
        return vram_manager.detect_gpu()
    except Exception as e:
        logger.warning(f"GPU detection failed: {e}")
        return {'name': None, 'total_gb': 0, 'free_gb': 0,
                'cuda_available': False}


# Statuses that end a step.  Counterpart to the in-flight set at :143
# ('loading', 'downloading'); 'selecting' is also in-flight.  Used to derive
# the `complete` flag the SetupProgressCard reads — see _update_step below.
_TERMINAL_STATUSES = frozenset({'ready', 'skipped', 'failed'})


def _update_step(model_type: str, **kwargs) -> None:
    with _lock:
        step = _state.steps.get(model_type)
        if step:
            for k, v in kwargs.items():
                setattr(step, k, v)
    # Push via WAMP so frontend SetupProgressCard updates in real-time
    try:
        from integrations.social.realtime import publish_event
        publish_event('setup_progress', {
            'type': 'setup_progress',
            'job_type': str(model_type),
            'model_name': kwargs.get('detail', ''),
            'status': kwargs.get('status', ''),
            # The card completes on Boolean(data.complete), NOT on `status`,
            # so a terminal status has to say so in the key the frontend
            # actually reads — otherwise every model card stays at "loading"
            # for the rest of the session even after the step finished.
            'complete': kwargs.get('status', '') in _TERMINAL_STATUSES,
            'message': kwargs.get('detail', ''),
        })
    except Exception:
        pass


def _refresh_vram() -> None:
    """Update VRAM readings after a model load."""
    try:
        from integrations.service_tools.vram_manager import vram_manager
        vram_manager.refresh_gpu_info()
        with _lock:
            _state.vram_free_gb = vram_manager.get_free_vram()
    except Exception:
        pass
