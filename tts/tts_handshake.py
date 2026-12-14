"""First-run TTS handshake smoke test.

Purpose
-------
The "Voice engine ready" banner in the chat UI used to flip to green
ON INSTALL-COMPLETE or ON PACKAGE-IMPORT-SUCCESS.  Both are proxy
signals that lied repeatedly in production.  The specific failure
captured in ``~/Documents/Nunba/logs/frozen_debug.log`` (2026-04-18
11:36:40) was: Indic Parler reported "Ready", then silently crashed
on the user's first message with
``ModuleNotFoundError: No module named 'sympy'`` (parler_tts →
transformers → torch.fx).  The banner lied; the user's chat fell
back to text-only without warning.

This module gates the "Ready" banner behind a verified synthesis of
a short, localized greeting phrase.  The flow:

    (engine reports load-success)
            │
            ▼
    run_handshake(engine, backend, lang)
            │
            ├──► synthesize GREETINGS[lang] via verify_backend_synth
            │        (same code path user's first chat hits)
            │
            ├──► validate bytes > MIN_AUDIO_BYTES AND duration ≥ 0.5s
            │
            ├──► on PASS: emit "tts_handshake" SSE with status=ready
            │        + attached audio payload so frontend plays it
            │
            └──► on FAIL: emit "tts_handshake" SSE with status=failed
                     + engine, short error, suggested fallbacks

Only the ``status='ready'`` event may flip the banner to green.
Any other outcome keeps it in an explicit failure state with
retry / switch-engine actions.

One-shot policy
---------------
The handshake is cached per ``(engine, lang)`` pair for the current
app session.  A user who rapidly toggles language must not re-synth
the greeting every single time — but a first boot, a manual retry,
or a backend switch DOES re-run it.
"""
from __future__ import annotations

import base64
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger("tts.tts_handshake")

# Minimum duration (in seconds) we accept as "audible greeting".
# ~0.5s rules out the empty-WAV / silent-failure class while not
# rejecting a short English phrase produced in a hurry.
MIN_DURATION_S: float = 0.5

# Minimum raw bytes — matches tts.verified_synth.MIN_AUDIO_BYTES so
# the two probes agree on what "non-trivial audio" means.
MIN_AUDIO_BYTES: int = 10_000

# Fallback ladder suggested to the user when the active backend fails.
# Ordered by compute weight (cheapest first), NOT by quality — the
# user is trying to hear something right now.
_FALLBACK_LADDER: tuple[str, ...] = ("piper", "kokoro", "f5")


# ──────────────────────────────────────────────────────────────────────
# In-process one-shot cache.  Keyed by (backend, lang) so toggling
# language re-runs the handshake for the new voice but does NOT re-run
# for the same pair.  Cleared explicitly by retry() / a backend swap.
# ──────────────────────────────────────────────────────────────────────
_cache_lock = threading.Lock()
_cache: dict[tuple[str, str], HandshakeResult] = {}


@dataclass
class HandshakeResult:
    """Outcome of a single handshake attempt.

    Mirrors the shape that the frontend's ``tts_handshake`` SSE
    listener consumes.  The dataclass is kept minimal — adding a
    field here requires the UI consumer to handle it too.
    """
    ok: bool
    engine: str
    lang: str
    phrase: str = ""
    n_bytes: int = 0
    duration_s: float = 0.0
    elapsed_s: float = 0.0
    err: str = ""
    audio_path: str = ""
    fallbacks: tuple[str, ...] = field(default_factory=tuple)

    def to_event(self) -> dict:
        """Serialize to the SSE payload the frontend consumes.

        Audio bytes are base64-encoded inline so the UI can play the
        clip without a second fetch.  On failure, no audio is
        attached — the UI renders the error + retry/switch actions.
        """
        payload: dict = {
            "type": "tts_handshake",
            "status": "ready" if self.ok else "failed",
            "engine": self.engine,
            "lang": self.lang,
            "phrase": self.phrase,
            "n_bytes": self.n_bytes,
            "duration_s": round(self.duration_s, 3),
            "elapsed_s": round(self.elapsed_s, 3),
            "err": self.err,
            "fallbacks": list(self.fallbacks) if not self.ok else [],
        }
        # Attach playable audio on success so the user actually HEARS
        # the greeting — the audio is part of the confidence signal,
        # not an afterthought.
        if self.ok and self.audio_path and os.path.exists(self.audio_path):
            try:
                with open(self.audio_path, "rb") as f:
                    payload["audio_b64"] = base64.b64encode(f.read()).decode("ascii")
            except OSError as e:
                # If we can't read our own temp file, the engine is
                # not ready regardless of what the verifier said.
                logger.warning("handshake: audio file unreadable: %s", e)
                payload["status"] = "failed"
                payload["err"] = f"audio unreadable: {e}"
        return payload


def _pick_greeting(lang: str | None) -> tuple[str, str]:
    """Return ``(lang_used, phrase)`` for the handshake.

    Falls back to ``GREETING_FALLBACK_LANG`` if the requested lang
    isn't in the canonical GREETINGS dict.  Importing lazily so a
    broken core.constants doesn't crash the whole TTS stack.
    """
    from core.constants import GREETING_FALLBACK_LANG, GREETINGS
    if lang and lang in GREETINGS:
        return lang, GREETINGS[lang]
    return GREETING_FALLBACK_LANG, GREETINGS[GREETING_FALLBACK_LANG]


def measure_duration(wav_path: str, n_bytes: int) -> float:
    """Return audio duration in seconds.

    Preferred path: ``soundfile`` gives us an accurate frames/rate
    reading.  Without soundfile (it does not import), a WAV is read by
    the standard library's ``wave``, which gives the same frames/rate
    from the file's own header.  Only a file neither can read gets a
    rough estimate from byte count assuming 16-bit mono at 22kHz —
    enough to distinguish "empty" from "half-second phrase".  The
    estimate is no longer used for a WAV: it read a 16 kHz voice
    (mms_tts) short, 0.5 s of audio as 0.36 s, and failed the gate.
    """
    try:
        import soundfile as sf  # type: ignore[import-not-found]
        with sf.SoundFile(wav_path) as f:
            if f.samplerate <= 0:
                return 0.0
            return len(f) / float(f.samplerate)
    except Exception as e:
        # Expected on a box without soundfile; logged so a short verdict
        # can be told from a broken install.
        logger.debug("measure_duration: soundfile did not read %s (%s: %s); "
                     "trying wave", wav_path, type(e).__name__, e)
    try:
        import wave
        with wave.open(wav_path, "rb") as w:
            rate = w.getframerate()
            return w.getnframes() / float(rate) if rate > 0 else 0.0
    except Exception as e:
        logger.debug("measure_duration: wave did not read %s (%s: %s); "
                     "using the byte estimate (16-bit mono, 22050 Hz)",
                     wav_path, type(e).__name__, e)
        # Fallback: bytes → seconds, 2 bytes/sample × 22050 Hz.
        return max(0.0, (n_bytes - 44) / (2 * 22050.0))


def _play_locally(wav_path: str) -> None:
    """Best-effort play the greeting through the default output device.

    Part of the confidence signal — the user must HEAR the greeting,
    not just see a green banner.  Failure is logged and swallowed
    (the frontend will still play via the base64 payload), so a
    missing ``sounddevice`` on the host never blocks the handshake
    from reporting PASS.
    """
    try:
        import sounddevice as sd  # type: ignore[import-not-found]
        import soundfile as sf  # type: ignore[import-not-found]
    except Exception as e:
        logger.info("handshake: local playback skipped (%s) — frontend "
                    "will play via b64 payload", e)
        return
    try:
        data, sr = sf.read(wav_path, dtype="float32")
        sd.play(data, sr, blocking=False)
    except Exception as e:
        logger.warning("handshake: local playback failed: %s", e)


def _broadcast(payload: dict) -> None:
    """Push the handshake result to the frontend via SSE.

    Uses the same ``broadcast_sse_event`` hook that setup_progress
    events ride on — we're reusing, not introducing a second
    notification lane.
    """
    try:
        import sys as _sys
        main_mod = _sys.modules.get("__main__")
        if main_mod and hasattr(main_mod, "broadcast_sse_event"):
            main_mod.broadcast_sse_event("tts_handshake", payload)
    except Exception as e:
        logger.warning("handshake: SSE broadcast failed: %s", e)


def _suggest_fallbacks(failed_backend: str) -> tuple[str, ...]:
    """Return the ordered fallback ladder, dropping the backend that
    just failed so the UI doesn't offer it as a "Switch engine"
    option.
    """
    return tuple(b for b in _FALLBACK_LADDER if b != failed_backend)


# The check's wall-clock budget (run_handshake's timeout_s), which also
# bounds setup's speed measure.
CHECK_BUDGET_S: int = 60


def measure_speech_cost(engine, backend: str, lang: str, phrase: str | None = None,
                        budget_s: float = CHECK_BUDGET_S, log=logger) -> bool:
    """Time ``backend`` warm, so a reply is cut into clips by what a line
    costs this voice here (tts_engine.SentencePipeline; owner 2026-12-04:
    "this shd be at model setup time").  run_handshake runs it after a pass;
    the boot warm-up runs it for a voice set up before setup measured
    (TTSEngine.measure_voice_if_unmeasured).  Kept on the engine
    (record_speech_cost) for this voice, language and the device it ran on.
    True when kept.

    It says ``phrase`` (the language's greeting when None), then the
    greeting said 2, 4, 8 ... times, until a line takes at least twice the
    greeting's time (the part of a call that grows with length has caught up
    with the part every call pays: the length the splitter decides around),
    or the next line would give more audio, or take more time, than
    ``budget_s`` leaves.  A straight line through those times gives
    per_call_s and per_char_s (a slope below zero is noise: none); the audio
    per char is their audio over their chars.

    Each line is the engine's measure_line, which counts a failure against
    nobody.  A line that fails or gives no audio, a voice that has not said
    where it runs, or a measure that ran past ``budget_s`` (boot, with models
    loading and the GPU shared) leaves the voice unmeasured and nothing else:
    one INFO line says why, clips stay one per sentence, and the next setup
    or boot measures again (owner 11-25: one failure never switches off a
    voice that worked).  Never raises; nothing is shown or played."""
    if not hasattr(engine, "speaks_on"):
        return False  # an engine with no such record (a test double, PiperTTS)
    if phrase is None:
        phrase = _pick_greeting(lang)[1]
    import tempfile
    started = time.monotonic()

    def _unmeasured(why):
        log.info("handshake: %s/%s speech cost unmeasured (%s); its clips stay "
                 "one per sentence, and the next setup or boot measures it again",
                 backend, lang, why)
        return False

    def _say(text):
        """(chars, seconds to make, seconds of audio), or None: no audio."""
        fd, path = tempfile.mkstemp(suffix=".wav", prefix=f"cost_{backend}_")
        os.close(fd)
        out = None
        try:
            t0 = time.monotonic()
            out = engine.measure_line(backend, text, path, language=lang)
            took = time.monotonic() - t0
            size = os.path.getsize(out) if out and os.path.exists(out) else 0
            audio = measure_duration(out, size) if size else 0.0
            return (len(text), took, audio) if audio > 0 else None
        finally:
            for made in {path, out}:
                if isinstance(made, str) and made and os.path.exists(made):
                    try:
                        os.unlink(made)
                    except OSError:
                        pass

    try:
        if not isinstance(engine.speaks_on(backend), str):
            return _unmeasured("the voice has not said which device it runs on")
        lines = [_say(phrase)]
        repeat = 1
        while lines[-1] is not None:
            _chars, took, audio = lines[-1]
            if len(lines) > 1 and took >= 2 * lines[0][1]:
                break
            if (2 * audio > budget_s
                    or time.monotonic() - started + 2 * took > budget_s):
                break
            repeat *= 2
            lines.append(_say(" ".join([phrase] * repeat)))
        spent = time.monotonic() - started
        if None in lines:
            return _unmeasured("a line gave no audio")
        if spent > budget_s:
            return _unmeasured(f"it took {spent:.0f}s, past its {budget_s:.0f}s budget")
        if len(lines) < 2:
            return _unmeasured("no time left in the budget for a longer line")
        n = [c for c, _t, _a in lines]
        t = [s for _c, s, _a in lines]
        mean_n, mean_t = sum(n) / len(n), sum(t) / len(t)
        spread = sum((x - mean_n) ** 2 for x in n)
        per_char = max(0.0, sum((x - mean_n) * (y - mean_t)
                                for x, y in zip(n, t)) / spread)
        per_call = max(0.0, mean_t - per_char * mean_n)
        per_audio = sum(a for _c, _t, a in lines) / sum(n)
        if not engine.record_speech_cost(backend, lang, per_call, per_char, per_audio):
            return _unmeasured("the voice has not said which device it runs on")
        log.info("handshake: %s/%s speech cost per_call_s=%.3f "
                 "per_char_s=%.5f audio_per_char_s=%.4f from %d lines "
                 "of %s chars", backend, lang, per_call, per_char,
                 per_audio, len(lines), n)
        return True
    except Exception as e:
        return _unmeasured(f"{type(e).__name__}: {e}")


def run_handshake(engine, backend: str,
                  lang: str | None = None,
                  timeout_s: int = CHECK_BUDGET_S,
                  broadcast: bool = True,
                  play_audio: bool = True,
                  *,
                  request_id: str | int | None = None,
                  user_id: str | int | None = None,
                  prompt_id: str | None = None) -> HandshakeResult:
    """Drive a first-run synthesis and verify audible output.

    This is the ONE function allowed to flip a "Voice engine ready"
    banner to green.  Call it after the engine's load path reports
    success; do not call it in parallel with load.

    Args:
        engine:     TTSEngine singleton.  Must expose
                    ``synthesize(text, path, language=...)``.
        backend:    Backend id (e.g. 'indic_parler', 'piper').
        lang:       ISO 639-1 code to greet in.  Falls back to
                    GREETING_FALLBACK_LANG when missing.
        timeout_s:  Wall-clock budget for synth + duration measurement.
                    First-run handshake should NOT block UI for >60s;
                    if the backend is that slow, the user needs to
                    know the voice isn't really ready.
        broadcast:  Push result via SSE (True in production, False
                    in unit tests that inspect the returned dataclass).
        play_audio: Play the clip locally so the user hears it.
        request_id: Optional correlation id from the calling HTTP /
                    WAMP request.  Task #335 J2 — reused, NOT a new
                    trace_id.
        user_id:    Optional correlation id — the signed-in Nunba
                    user or guest_id triggering the handshake.
        prompt_id:  Optional canonical agent-persona id (e.g.
                    ``"speech_companion"``) — see commit ace96769.

    Returns:
        ``HandshakeResult`` — ``ok=True`` ONLY when synth produced
        audio that passed both the byte-count AND duration checks.

    This function never raises.  All failure modes are captured in
    ``result.err`` and the SSE payload.
    """
    # Task #335 J2: correlation-id stamp.  All four existing ids are
    # optional — missing ones are dropped by log_ctx so this helper
    # remains backward compatible with callers that have none.
    from desktop.log_ctx import log_ctx
    log = log_ctx(logger,
                  request_id=request_id,
                  user_id=user_id,
                  prompt_id=prompt_id)

    lang_used, phrase = _pick_greeting(lang)
    cache_key = (backend, lang_used)

    # Fast path: one-shot per (engine, lang) per session.
    with _cache_lock:
        cached = _cache.get(cache_key)
    if cached is not None:
        log.debug("handshake: cache hit for %s/%s (ok=%s)",
                  backend, lang_used, cached.ok)
        return cached

    # Import lazily so broken HARTOS modules don't crash boot.
    import importlib
    try:
        vs = importlib.import_module("tts.verified_synth")
    except Exception as e:
        result = HandshakeResult(
            ok=False, engine=backend, lang=lang_used, phrase=phrase,
            err=f"verified_synth unavailable: {e}",
            fallbacks=_suggest_fallbacks(backend),
        )
        if broadcast:
            _broadcast(result.to_event())
        return result

    import tempfile
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".wav", prefix=f"handshake_{backend}_")
    os.close(tmp_fd)

    # Delegate the actual synthesis to verify_backend_synth so there's
    # ONE code path that drives real synth for probing — do not duplicate.
    # verify_backend_synth chooses its phrase from core.constants.GREETINGS
    # (we refactored _TEST_PHRASES to import from there), so passing
    # lang=lang_used keeps the two in lock-step.
    t0 = time.monotonic()
    verdict = vs.verify_backend_synth(
        engine, backend, lang=lang_used,
        min_bytes=MIN_AUDIO_BYTES, timeout_s=timeout_s,
    )
    elapsed = time.monotonic() - t0

    # The verifier tears down its own temp file, so we synth again
    # into our own path only when verifier PASSED — we need the bytes
    # to play + attach to SSE.  On FAIL we already have enough info.
    if not verdict.ok:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        result = HandshakeResult(
            ok=False, engine=backend, lang=lang_used, phrase=phrase,
            n_bytes=verdict.n_bytes, elapsed_s=elapsed,
            err=verdict.err or "synthesis produced no audio",
            fallbacks=_suggest_fallbacks(backend),
        )
        with _cache_lock:
            _cache[cache_key] = result
        if broadcast:
            _broadcast(result.to_event())
        log.warning("handshake: %s/%s FAIL — %s",
                    backend, lang_used, result.err)
        return result

    # Re-run synth to keep the bytes around for playback.  Same code
    # path — no parallel synth lane.
    try:
        if hasattr(engine, "set_backend"):
            try:
                prev = getattr(engine, "_active_backend", None)
                engine.set_backend(backend)
            except Exception:
                prev = None
        else:
            prev = None
        # A probe nobody asked for is not a language the person spoke
        # (rv_tts nit on a6e9106e): warm_up keeps it out of the record.
        engine.synthesize(phrase, tmp_path, language=lang_used, warm_up=True)
        if prev and hasattr(engine, "set_backend"):
            try:
                engine.set_backend(prev)
            except Exception:
                pass
    except Exception as e:
        log.warning("handshake: post-verify synth failed: %s", e)

    n_bytes = os.path.getsize(tmp_path) if os.path.exists(tmp_path) else 0
    duration_s = measure_duration(tmp_path, n_bytes) if n_bytes else 0.0
    ok = (n_bytes >= MIN_AUDIO_BYTES) and (duration_s >= MIN_DURATION_S)

    err = ""
    if not ok:
        # Verifier PASSED but our repeat synth or duration check didn't.
        # Report honestly — the banner must reflect reality, not the
        # most optimistic probe result.
        if n_bytes < MIN_AUDIO_BYTES:
            err = f"audio too small ({n_bytes}B < {MIN_AUDIO_BYTES}B)"
        else:
            err = (f"duration too short ({duration_s:.2f}s < "
                   f"{MIN_DURATION_S}s)")

    result = HandshakeResult(
        ok=ok, engine=backend, lang=lang_used, phrase=phrase,
        n_bytes=n_bytes, duration_s=duration_s, elapsed_s=elapsed,
        err=err, audio_path=tmp_path if ok else "",
        fallbacks=() if ok else _suggest_fallbacks(backend),
    )

    with _cache_lock:
        _cache[cache_key] = result

    if ok and play_audio:
        _play_locally(tmp_path)

    if broadcast:
        _broadcast(result.to_event())

    if ok:
        log.info("handshake: %s/%s PASS (%d bytes, %.2fs audio, %.1fs total)",
                 backend, lang_used, n_bytes, duration_s, elapsed)
        measure_speech_cost(engine, backend, lang_used, phrase, timeout_s, log)
    else:
        log.warning("handshake: %s/%s FAIL — %s",
                    backend, lang_used, err)

    return result


def retry(engine, backend: str, lang: str | None = None,
          timeout_s: int = 60,
          *,
          broadcast: bool = True,
          play_audio: bool = True,
          request_id: str | int | None = None,
          user_id: str | int | None = None,
          prompt_id: str | None = None) -> HandshakeResult:
    """User clicked "Retry" — clear the cached verdict and re-run.

    Public helper so the API / UI layer doesn't have to reach into
    ``_cache`` directly.  Correlation ids (task #335 J2) flow
    through to ``run_handshake`` when the caller has them.
    ``broadcast`` and ``play_audio`` as in run_handshake: a check nobody
    asked for (the TTS engine's quiet heal of a demoted voice) passes False
    for both.
    """
    lang_used, _ = _pick_greeting(lang)
    with _cache_lock:
        _cache.pop((backend, lang_used), None)
    return run_handshake(engine, backend, lang=lang_used,
                         timeout_s=timeout_s,
                         broadcast=broadcast,
                         play_audio=play_audio,
                         request_id=request_id,
                         user_id=user_id,
                         prompt_id=prompt_id)


def invalidate(backend: str | None = None) -> None:
    """Clear cached verdicts.

    Called from the engine's backend-swap path so switching to a new
    backend forces a fresh handshake for that (backend, lang) pair.
    """
    with _cache_lock:
        if backend is None:
            _cache.clear()
        else:
            for key in [k for k in _cache if k[0] == backend]:
                _cache.pop(key, None)


# ──────────────────────────────────────────────────────────────────────
# #219 verified-only ladder gate
#
# The ladder in tts_engine._select_backend_for_language consults these
# two predicates so the user-blocking selection prefers backends that
# have a CONFIRMED PASSING handshake (is_verified_backend == True) and
# skips ones with a CONFIRMED FAILING handshake (is_known_failed ==
# True).  Backends with no cache entry at all stay candidates for the
# fallback pass — they may not be verified yet, but they haven't been
# proven broken either.
#
# Single source of truth: the same _cache dict that run_handshake
# already writes.  We do NOT introduce a parallel "verified" set —
# that would drift.
# ──────────────────────────────────────────────────────────────────────


def is_verified_backend(backend: str) -> bool:
    """True iff any cached handshake for `backend` (across all langs)
    finished with ok=True.

    Used by the ladder to prefer backends that have produced real
    audio at least once this session.  An empty cache returns False;
    the ladder falls back to the runnable-only pass when no backend
    is yet verified.
    """
    with _cache_lock:
        for key, result in _cache.items():
            if key[0] == backend and result.ok:
                return True
    return False


def is_known_failed(backend: str) -> bool:
    """True iff every cached handshake for `backend` finished with
    ok=False.

    Backends in this state are confirmed-broken — the ladder skips
    them on the user-blocking path even when their package import
    succeeds (the most common shape: pip+import work but synth crashes
    with a missing transitive dep / CUDA OOM / safetensors mismatch).
    Returning False when the cache has no entry is intentional: an
    unprobed backend has not been proven broken.
    """
    found_any = False
    with _cache_lock:
        for key, result in _cache.items():
            if key[0] == backend:
                found_any = True
                if result.ok:
                    return False
    return found_any
