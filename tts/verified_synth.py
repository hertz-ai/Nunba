"""Verified-signal gate for TTS "Ready" claims.

Root-cause class this module addresses:
    Every user-visible "Ready / healthy / loaded / allocated / verified"
    state in Nunba was historically emitted from a proxy signal
    (pip exit code, dict-write, `exec("import X")`, spawn-returned)
    rather than a verified signal (the thing the user asked for
    actually happened).

    This module replaces the shallowest costume of that bug — the
    TTS "Ready" card — with a verifier that drives the SAME
    `synthesize_to_bytes` path the user's first chat message would
    hit, and asserts non-empty audio came out.

Contract:
    verify_backend_synth(engine, backend, lang=None,
                         min_bytes=10_000, timeout_s=120) -> Result

    where Result is a dataclass with:
        ok       : bool   — True iff synthesis produced audio >= min_bytes
        n_bytes  : int    — actual bytes produced (0 on total failure)
        err      : str    — short error string, empty on success
        elapsed_s: float  — wall time of the synth call

    Callers MUST treat `ok == True` as the only valid trigger for
    a "Ready" claim. No other signal is acceptable. If this function
    returns ok=False, the backend is NOT ready regardless of what
    pip, importlib, or the worker spawn said.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

# Minimum bytes for a "real" audio file.
# A 500ms mono 22kHz WAV is ~22KB, a 2s WAV is ~88KB.
# 10KB excludes truncated/error files while allowing short test phrases.
MIN_AUDIO_BYTES = 10_000

# Test phrases come from the canonical GREETINGS dict in
# core.constants.  Historically this module defined its own
# _TEST_PHRASES — that was a parallel-path DRY violation (the same
# concept "localized sample phrase for the handshake" lived in two
# places and drifted).  One writer, one source of truth.
#
# Imported at module scope so tests that AST-inspect this file still
# see no inline dict literal.  See tests/test_greetings_constants.py
# for the guard.
from core.constants import GREETING_FALLBACK_LANG as _FALLBACK_LANG
from core.constants import GREETINGS as _TEST_PHRASES  # noqa: F401


@dataclass
class Result:
    """Result of a verified-synth check. See module docstring."""
    ok: bool
    n_bytes: int
    err: str
    elapsed_s: float

    def __bool__(self) -> bool:
        return self.ok


def _backend_err_log_path(backend: str) -> str:
    """Path to the per-backend error sidecar.

    Lives in the one log folder, HARTOS core.platform_paths.get_log_dir(),
    so support / operators can grep one location for "what blew up in TTS
    today" instead of hunting through journalctl + a python traceback that
    was swallowed by an upstream `if result_path: ...` gate.  That owner
    also keeps a source run under pytest off the real folder: until #384
    this joined ~/Documents/Nunba/logs itself, and tests wrote 96 fake
    'RuntimeError: fail' tracebacks into the owner's real tts_kokoro.err,
    which hid the real cause of Kokoro's 2026-12-06 demotion.

    A path only: the writer makes the folder, inside its own try
    (_surface_backend_exception), which asks for the path once and hands
    the same value to handle_exception's context.
    """
    from core.platform_paths import get_log_dir
    return os.path.join(get_log_dir(), f"tts_{backend}.err")


def _surface_backend_exception(backend: str, err: BaseException,
                               language: str | None = None) -> None:
    """Append the FULL traceback for a backend failure to a dedicated file.

    The chatterbox / F5 / parler synth wrappers historically swallowed
    their internal exception (FileNotFoundError on missing weights,
    safetensors HeaderTooLarge, RuntimeError on CUDA OOM, ImportError
    for resemble-perth) — all the caller saw was `result_path is None`
    and the warning "synthesize returned no path", which is useless
    for triage.

    Appending the traceback here gives the test plan and the operator
    a single grep-able artefact that names the actual blast radius.
    Failure to write the sidecar must NEVER mask the underlying error
    — this function is best-effort and silently no-ops on disk-full /
    permission-denied so the synth gate keeps reporting on the bigger
    problem.
    """
    # Asked once: when core.platform_paths cannot be imported, a second
    # ask while building the goal's context raised too and no goal was
    # filed (#384 review m1).  None then tells the goal there is no file.
    path = None
    try:
        path = _backend_err_log_path(backend)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        ts = time.strftime("%Y-%m-%dT%H:%M:%S")
        with open(path, "a", encoding="utf-8") as fp:
            fp.write(f"\n=== {ts} backend={backend} ===\n")
            fp.write(f"{type(err).__name__}: {err}\n")
            fp.write(traceback.format_exc())
    except (OSError, ImportError):  # no log dir, or no core.platform_paths
        pass

    # Also route the failure to the agent self-heal pipeline so an
    # autonomous coding agent can investigate.  Previously every TTS
    # probe failure (chatterbox CUDA crash, f5_tts argparse exit=2,
    # indic_parler missing transitive, kokoro/melo missing primary)
    # landed in the .err sidecar and stopped there — the agent never
    # saw it (only 2 production sites called handle_exception per the
    # 2026-05-04 audit: gpu_worker.py:501 and package_installer.py:1001).
    # Wire it in here at the single chokepoint so all probe paths
    # benefit at once.  Best-effort: never raises, matches the
    # "probing must never raise" contract from the caller.  5-min
    # throttle in error_advice keys on (category, fingerprint) so
    # repeated failures of the SAME shape only file ONE goal per
    # window — chatterbox failing 50× per session = 1 goal, not 50.
    #
    # A name TTSEngine cannot build (e.g. 'neuair', a mangled catalog id,
    # 2026-09-22..26) is a caller bug, not a broken backend: a self-heal
    # goal for it can never succeed (repair_backend_venv rejects unknown
    # names) and lived for days.  It is still logged and sent to Sentry;
    # it just files no agent goal.
    try:
        from tts.tts_engine import _is_engine_backend
        remediable = _is_engine_backend(backend)
    except Exception as judge_err:
        # Cannot judge the name: keep filing the goal, and say why.
        remediable = True
        logger.warning(
            "TTS probe of %r: could not import tts.tts_engine to judge the "
            "backend name (%s: %s); filing the self-heal goal as before",
            backend, type(judge_err).__name__, judge_err)
    try:
        from core.error_advice import handle_exception
        handle_exception(
            err,
            category='tts.probe',
            severity='high',
            agent_remediation=remediable,
            context={
                'backend': backend,
                'err_log_path': path,
                # The line's language: a recovery in another language does
                # not close this goal (core.error_advice.report_recovery).
                **({'language': language} if language else {}),
                # The hint points at the goal's own traceback, which
                # error_advice writes with its causes: a self-heal goal has
                # no owner on this node, so goal_files refuses it the
                # sidecar, and an agent told to read it asked the owner to
                # pick it instead (owner 12-06: "agent heal piper is asking
                # to choose files why"; 4 of 8 cards).
                'remediation_hint': (
                    f"Probe of TTS backend '{backend}' failed.  Its "
                    f"traceback, causes included, is in this goal's "
                    f"text; the .err sidecar at context.err_log_path is "
                    f"for a person, and this goal cannot open it: never "
                    f"ask the person for it.  Then check tts/package_installer.py for the "
                    f"install plan and integrations/channels/media/"
                    f"tts_router.py for the EngineSpec.  Common "
                    f"patterns: missing primary package (re-run "
                    f"install_backend_full), CUDA conflict (move to "
                    f"venv quarantine like indic_parler), worker "
                    f"argparse mismatch (check tts/<backend>_worker.py)."
                ),
            },
        )
    except Exception:
        pass


def _pick_test_phrase(backend: str, lang: str | None) -> str:
    """Pick a test phrase based on backend capability + requested lang.

    Falls back to the canonical GREETING_FALLBACK_LANG ('en') when
    the requested lang isn't in GREETINGS.
    """
    if lang and lang in _TEST_PHRASES:
        return _TEST_PHRASES[lang]
    # Indic Parler without an explicit lang → Tamil (primary target cohort).
    if backend == 'indic_parler' and not lang and 'ta' in _TEST_PHRASES:
        return _TEST_PHRASES['ta']
    return _TEST_PHRASES[_FALLBACK_LANG]


def _hf_offline_reason() -> str | None:
    """Surface HF_HUB_OFFLINE / TRANSFORMERS_OFFLINE env flags as a
    user-readable reason.  Returns None if neither is set so the
    synth path can proceed.

    Used by verify_backend_synth to fail fast with a clear
    "download failed" message instead of silently stalling on a
    HuggingFace request that cannot complete.  Before this, the
    observed failure mode was the Ready card hanging for minutes
    while the probe retried a network call against a machine with
    no route to huggingface.co.
    """
    import os as _os
    if _os.environ.get("HF_HUB_OFFLINE") == "1":
        return ("HF_HUB_OFFLINE=1 and model weights not cached — "
                "download failed (network offline or unreachable)")
    if _os.environ.get("TRANSFORMERS_OFFLINE") == "1":
        return ("TRANSFORMERS_OFFLINE=1 and model weights not cached — "
                "download failed")
    return None


def _probe_backend_for_error(engine, backend: str, text: str,
                             lang: str | None) -> None:
    """Call the backend instance directly to capture the raw exception.

    The engine's `synthesize` path catches every per-backend failure
    and routes through `_synthesize_with_fallback`, which logs only at
    DEBUG level. By the time we see `result_path is None` here, the
    actual exception is gone. This helper reaches into
    `engine._backends[backend]` (or instantiates one via
    `_create_backend`) and re-runs synth so the exception is RAISED
    out, then `_surface_backend_exception` writes the traceback to
    the per-backend `.err` sidecar.

    #212 — every silent-exit path now writes a synthetic sidecar entry.
    Previously three paths returned silently with no diagnostic trace:
      (a) `_create_backend` returns None
      (b) engine has no `_backends` attr and no `_create_backend` method
      (c) `inst.synthesize()` returns None without raising — the
          backend's own try/except swallowed the underlying failure
    The third case is the post-#86 chatterbox-turbo failure mode:
    worker boots ("verified runnable"), inference call completes, but
    the backend impl returns None on internal error.  Without a
    synthetic entry the sidecar stays stale and the deep-probe is
    useless for triage — same shape as the bug
    _surface_backend_exception itself was built to fix.

    Safe to call always: any failure in this probe is itself swallowed
    so a logging path can't mask the bigger picture.
    """
    try:
        backends = getattr(engine, '_backends', None) or {}
        inst = backends.get(backend)
        if inst is None and hasattr(engine, '_create_backend'):
            try:
                inst = engine._create_backend(backend)
                if inst is not None:
                    backends[backend] = inst
            except Exception as e:
                _surface_backend_exception(backend, e, language=lang)
                return
        if inst is None:
            _surface_backend_exception(backend, RuntimeError(
                f"Backend {backend!r} unreachable via deep-probe: no "
                f"existing instance in engine._backends and "
                f"_create_backend "
                f"{'returned None' if hasattr(engine, '_create_backend') else 'method absent'}. "
                f"Investigate the EngineSpec wiring in "
                f"integrations/channels/media/tts_router.py and the "
                f"backend factory in tts/tts_engine.py."
            ), language=lang)
            return
        with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as fp:
            probe_path = fp.name
        try:
            result = inst.synthesize(text=text, output_path=probe_path,
                                     language=lang or 'en')
            # Backend completed without raising but produced no audio.
            # Write a synthetic sidecar entry so the operator/self-heal
            # agent has something concrete to investigate instead of a
            # silent "no path" UI message with no backend trace.
            probe_exists = os.path.exists(probe_path)
            probe_size = os.path.getsize(probe_path) if probe_exists else 0
            if not result or not probe_exists or probe_size < 100:
                _surface_backend_exception(backend, RuntimeError(
                    f"Backend {backend!r} synthesize() returned silently "
                    f"without raising — no usable audio produced "
                    f"(returned={result!r}, output_path_exists={probe_exists}, "
                    f"output_bytes={probe_size}).  The backend impl has an "
                    f"internal try/except swallowing the real failure.  "
                    f"Inspect the backend's synthesize() in tts_router.py "
                    f"EngineSpec or the per-backend impl module; convert "
                    f"the swallowed exception into a raise so future "
                    f"failures hit the standard sidecar path."
                ), language=lang)
        except Exception as e:
            _surface_backend_exception(backend, e, language=lang)
        finally:
            try:
                if os.path.exists(probe_path):
                    os.unlink(probe_path)
            except OSError:
                pass
    except Exception:
        # Probing must never raise — it's a diagnostic side-channel.
        pass


def verify_backend_synth(engine, backend: str,
                         lang: str | None = None,
                         min_bytes: int = MIN_AUDIO_BYTES,
                         timeout_s: int = 120) -> Result:
    """Run a real synthesis against `backend` and verify audio was produced.

    This is the ONLY function allowed to gate a TTS "Ready" claim.
    It drives the same synthesize_to_bytes → _backends[backend].synthesize
    path a user's chat message hits, with a minimal language-appropriate
    test phrase, and returns the measured result.

    Args:
        engine:     A TTSEngine instance (singleton, typically).
        backend:    Backend id (e.g. 'indic_parler', 'piper',
                    'chatterbox_turbo').
        lang:       Language hint for the test phrase. Optional.
        min_bytes:  Minimum audio bytes to consider a pass. Default 10KB.
        timeout_s:  Max wall time for the synth call. Default 120s
                    (allows first-run model download).

    Returns:
        Result(ok, n_bytes, err, elapsed_s).

    This function NEVER raises. All failure modes land in `err`.
    """
    text = _pick_test_phrase(backend, lang)
    logger.info("verified_synth: probing backend=%s lang=%s text=%r",
                backend, lang, text)

    # Reserve a temp file path up front so the timeout path can clean up.
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".wav", prefix="verify_")
    os.close(tmp_fd)

    # Box so the worker thread can return its outcome to us without
    # raising across thread boundaries.
    box = {'ok': False, 'n_bytes': 0, 'err': '', 'done': False}

    def _worker():
        try:
            # Prefer the backend-scoped synth path when the engine exposes
            # one, else fall back to the active-backend synth. The key
            # invariant: use the SAME code path the user hits, not a
            # private helper.
            if hasattr(engine, 'verify_synth_via_backend'):
                result_path = engine.verify_synth_via_backend(
                    backend, text, tmp_path, language=lang)
            else:
                # Temporarily switch active backend, synth, restore.
                prev = getattr(engine, '_active_backend', None)
                try:
                    if hasattr(engine, 'set_backend'):
                        engine.set_backend(backend)
                    result_path = engine.synthesize(
                        text, tmp_path, language=lang)
                finally:
                    if prev and hasattr(engine, 'set_backend'):
                        try:
                            engine.set_backend(prev)
                        except Exception:
                            pass

            if result_path and os.path.exists(result_path):
                box['n_bytes'] = os.path.getsize(result_path)
                box['ok'] = box['n_bytes'] >= min_bytes
                if not box['ok']:
                    box['err'] = f"audio too small ({box['n_bytes']}B < {min_bytes}B)"
            else:
                # synthesize() returned None — the engine's internal
                # fallback chain swallowed the actual exception.  Probe
                # the backend instance directly so the underlying error
                # (FileNotFoundError / RuntimeError / WorkerCrash etc.)
                # is captured in the per-backend sidecar log.
                box['err'] = "synthesize returned no path"
                _probe_backend_for_error(engine, backend, text, lang)
        except Exception as e:
            box['err'] = f"{type(e).__name__}: {e}"[:200]
            _surface_backend_exception(backend, e, language=lang)
        finally:
            box['done'] = True

    t0 = time.monotonic()
    worker = threading.Thread(target=_worker, daemon=True, name=f"verify-{backend}")
    worker.start()
    worker.join(timeout=timeout_s)
    elapsed = time.monotonic() - t0

    if not box['done']:
        # Worker still running — timed out.
        box['err'] = f"timed out after {timeout_s}s"
        # Let the worker continue in the background; we return the
        # verdict now so the UI isn't blocked.

    # Best-effort cleanup. If the worker is still writing we may leak
    # a temp file; OS will reap it on reboot. Not worth a race here.
    try:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
    except OSError:
        pass

    ok = box['ok']
    result = Result(
        ok=ok,
        n_bytes=box['n_bytes'],
        err=box['err'],
        elapsed_s=elapsed,
    )
    if ok:
        logger.info("verified_synth: backend=%s PASS (%d bytes in %.1fs)",
                    backend, result.n_bytes, elapsed)
    else:
        logger.warning("verified_synth: backend=%s FAIL — %s (elapsed=%.1fs)",
                       backend, result.err or "no error captured", elapsed)
    return result
