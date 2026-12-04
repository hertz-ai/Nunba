"""
hartos_backend_adapter.py - Adapter to route requests to hart-backend

This module provides proxy functions to forward API requests to the hart-backend
package, allowing Nunba to use the full LangChain-powered chat, social, and prompt
capabilities while keeping desktop-specific features local.

In bundled/pip-installed mode (NUNBA_BUNDLED env var set by main.py):
  - Tier-1: direct in-process import of hart_intelligence (no ports)
  - Tier-2: llama.cpp fallback (if import fails)
  - HTTP proxy to port 6777 is NEVER used in bundled mode.

In standalone mode (no NUNBA_BUNDLED):
  - Tier-1: direct import (if pip-installed)
  - Tier-2: HTTP proxy to port 6777
  - Tier-3: llama.cpp fallback

Usage:
    from routes.hartos_backend_adapter import chat, get_prompts, social_api
"""

import importlib
import json
import logging
import os
import sys
import time
from functools import wraps
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)

# Detect bundled mode: PyInstaller frozen or NUNBA_BUNDLED env var.
# In bundled mode, direct in-process import won't work (hart_intelligence not bundled),
# but HTTP proxy to port 6777 is allowed if the service is running externally.
_BUNDLED_MODE = bool(os.environ.get('NUNBA_BUNDLED') or getattr(sys, 'frozen', False))

# Enable HARTOS tracing by default in Nunba.
#
# HISTORY, and two parts of it no longer hold. AGENT_ENGINE was made OPT-IN by
# a 2026-04-19 regression fix: default-true caused a 244s cold-boot stall in
# frozen builds because `init_agent_engine` transitively pulled
# autogen → openai → langchain → transformers → sympy at IMPORT time, racing
# Nunba's own `hartos-init` thread below.  Smoking gun was HARTOS commit
# 41d99d6 ("master key changes with embodied Ai integration", 2026-02-12),
# which added the unconditional init_agent_engine(app) call to init_social.
#
# 1. The import chain is no longer eager.  HARTOS
#    integrations/agent_engine/__init__.py now imports only `os` and `logging`
#    at module scope; every heavy dependency sits inside a function, and a
#    comment there says so explicitly.  The 244s stall is not a reason to keep
#    this off any more, whatever else is.
#
# 2. "Flat desktop users get no benefit from it (it's a hive/central-tier
#    daemon)" is not the architecture.  Any machine running Nunba or HARTOS is
#    a hive node, flat included.  The FederatedAggregator that reports a node
#    into hive-census lives in agent_engine, so a desktop with the engine off
#    registers as a peer and never federates: it appears in the peer table and
#    contributes nothing.  Measured on the live network, hive-census reported
#    ONE node against 66 registered peers, for exactly this class of reason.
#
# What is still true is the gate in app.py: the engine is enabled only when an
# LLM is configured, because agent_daemon's tick path uses speculative dispatch
# and starting it without a reachable LLM emits errors.  That is a real
# constraint and is left alone here.
os.environ.setdefault('AGENT_LIGHTNING_ENABLED', 'true')

# Configuration
HARTOS_BACKEND_URL = os.environ.get('HARTOS_BACKEND_URL', 'http://localhost:6777')
HEVOLVE_SOCIAL_URL = os.environ.get('HEVOLVE_SOCIAL_URL', f'{HARTOS_BACKEND_URL}/api/social')
REQUEST_TIMEOUT = 60  # seconds (read timeout)
AGENT_CREATION_TIMEOUT = 300  # seconds (5 min for agent creation via autogen)
CONNECT_TIMEOUT = 3   # seconds (connection timeout - fail fast if port is dead)

# Session with no retries — fail fast when port 6777 is dead instead of
# urllib3's default 3 retries (which turns a 3s timeout into 12s).
_session = requests.Session()
_session.mount('http://', HTTPAdapter(max_retries=Retry(total=0)))
_session.mount('https://', HTTPAdapter(max_retries=Retry(total=0)))

# Circuit breaker: after N consecutive HTTP failures, stop trying port 6777
# and go straight to fallback (llama.cpp). Resets on success or after cooldown.
_http_fail_count = 0
_HTTP_FAIL_THRESHOLD = 2  # After 2 failures, skip HTTP and go to fallback
_http_fail_time = 0       # Timestamp of the last failure (epoch seconds)
_HTTP_FAIL_COOLDOWN = 60  # Seconds before retrying after circuit breaker opens

# ── Thinking Trace Capture ──────────────────────────────────────────────
# In local/desktop mode, crossbar (WAMP) is not running. The autogen pipeline
# in create_recipe.py / reuse_recipe.py publishes thinking traces (priority=49)
# via publish_async → crossbar, but those messages silently vanish.
# We monkey-patch publish_async in all 3 modules so thinking traces are
# captured into a thread-safe deque, then drained into the HTTP response.
import threading as _threading
from collections import OrderedDict as _OrderedDict

# Per-request thinking traces — isolated by request_id to prevent daemon
# traces from leaking into user chat responses.
# OrderedDict preserves insertion order so FIFO eviction works correctly
# (request_ids are UUIDs — alphabetical sort ≠ chronological order).
_thinking_traces_by_request = _OrderedDict()  # {request_id: [traces]}
_thinking_traces_lock = _threading.Lock()


def _capture_thinking(message):
    """Capture priority-49 thinking messages into per-request trace buffer."""
    try:
        import json as _json
        msg = message if isinstance(message, dict) else _json.loads(message)
        if isinstance(msg, dict) and msg.get('priority') == 49 and msg.get('action') == 'Thinking':
            req_id = msg.get('request_id') or msg.get('request_Id') or 'unknown'
            with _thinking_traces_lock:
                if req_id not in _thinking_traces_by_request:
                    _thinking_traces_by_request[req_id] = []
                _thinking_traces_by_request[req_id].append(msg)
                # Cap per-request to 50 traces
                if len(_thinking_traces_by_request[req_id]) > 50:
                    _thinking_traces_by_request[req_id] = _thinking_traces_by_request[req_id][-50:]
                # Evict oldest request (FIFO via OrderedDict insertion order)
                if len(_thinking_traces_by_request) > 20:
                    _thinking_traces_by_request.popitem(last=False)
    except Exception:
        pass


def drain_thinking_traces(request_id=None):
    """Drain thinking traces for a specific request.

    Returns only traces matching the given request_id. Daemon traces
    (request_id starting with 'daemon_' or 'unknown') are never returned
    to user-facing callers — they belong to background agent tasks.
    """
    with _thinking_traces_lock:
        if request_id and request_id in _thinking_traces_by_request:
            return _thinking_traces_by_request.pop(request_id)
        if request_id:
            # Specific request_id not found — return empty, don't drain daemon traces
            return []
        # No request_id: drain only non-daemon traces (backward compat)
        user_traces = []
        daemon_keys = []
        for req_id, traces in _thinking_traces_by_request.items():
            if req_id == 'unknown' or str(req_id).startswith('daemon_'):
                daemon_keys.append(req_id)
            else:
                user_traces.extend(traces)
        # Remove drained user traces, keep daemon traces
        for key in list(_thinking_traces_by_request.keys()):
            if key not in daemon_keys:
                del _thinking_traces_by_request[key]
        return user_traces


def _capturing_thinking(publish):
    """``publish`` (HARTOS's publish_async, or a recipe module's delegate to
    it) wrapped so that each message it publishes also reaches
    _capture_thinking.

    ``skip_crossbar`` is publish_async's own flag: it keeps a message on this
    node's own legs and off central's crossbar, which is how HARTOS pushes a
    finished Reel Studio reel (amendment A9 e).  The wrapper forwards it only
    when it is set.  Every other message reaches ``publish`` exactly as
    before, as (topic, message, timeout).  A publisher that predates the flag
    therefore still takes every other message, and refuses a push that needs
    the flag, so HARTOS reports that push undelivered rather than sending it
    over the crossbar.
    """
    def _publish(topic, message, timeout=2.0, skip_crossbar=False):
        flags = {'skip_crossbar': True} if skip_crossbar else {}
        result = publish(topic, message, timeout, **flags)
        _capture_thinking(message)
        return result
    return _publish


# ── Non-blocking HARTOS import — starts immediately, doesn't block main.py ──
# LangChain + helper imports take 30s. Instead of blocking module load,
# we start the import in a background thread immediately. By the time the
# user sends their first message, it's usually already done.
_hartos_backend_available = False
_hevolve_app = None
_active_tier = "unknown"
_hartos_init_lock = _threading.Lock()
_hartos_initialized = False


def is_hartos_initialized() -> bool:
    """Whether HARTOS (langchain) has finished loading in this process.

    The flag behind chat()'s "still loading" answer, read-only.  The HARTOS
    distributed worker asks it before claiming a task, because a claim the
    adapter would answer with a warm-up notice is deferred and re-queued, and
    each of those is a full coordinator-ledger write (measured 2026-09-20 on
    the installed build: 18 full writes of a 72 MB ledger per minute).
    """
    return bool(_hartos_initialized)


# NOTE: `_ensure_hartos` is defined later (after `_background_hartos_init`),
# where it can lazy-spawn the init thread if `start_hartos_init_background()`
# wasn't called explicitly.  Historically there was an earlier stub here; it
# was removed 2026-04-19 to avoid a confusing duplicate definition.


def _attempt_hartos_init():
    """One attempt at importing HARTOS.  Returns True on success, False on failure.

    Split out from `_background_hartos_init` so the outer driver can retry
    transient failures (e.g. corrupt dist-info during pip activity, network
    flake during HF model warmup) without making each attempt a separate
    background thread.

    DOES NOT mark `_hartos_initialized = True` on failure — the retry loop
    decides when to give up so a transient error stops cascading into
    "Tier-1 dead for the rest of the process lifetime."  See 2026-04-26
    incident: a one-shot KeyError from transformers' packages_distributions
    scan left the agent daemon dead and the admin dashboard empty until
    process restart.
    """
    global _hartos_backend_available, _hevolve_app, _active_tier, _hartos_initialized

    with _hartos_init_lock:
        if _hartos_initialized:
            return True
        try:
            # ── CANONICAL LOADER ──────────────────────────────────────
            # This single thread is the ONLY place in the entire
            # ecosystem that may eager-import hart_intelligence.  Every
            # other reader uses ``core.safe_hartos_attr.safe_hartos_attr``
            # (a sys.modules dict lookup) so worker threads never race
            # the import lock.  The TID251 noqa below is intentional and
            # required — see HARTOS pyproject.toml [tool.ruff.lint.
            # flake8-tidy-imports.banned-api] for the rule rationale.
            from hart_intelligence import app as hevolve_app  # noqa: TID251
            _hartos_backend_available = True
            _hevolve_app = hevolve_app
            _active_tier = "Tier-1 (direct in-process LangChain)"
            logger.info("=" * 60)
            logger.info("BACKEND ADAPTER: Tier-1 ACTIVE — hart-backend loaded (background)")
            logger.info("=" * 60)

            # Patch publish_async for thinking traces (_capturing_thinking,
            # which also forwards publish_async's skip_crossbar flag)
            import hart_intelligence as _lgapi  # noqa: TID251
            _lgapi.publish_async = _capturing_thinking(_lgapi.publish_async)

            for _mod_name in ('create_recipe', 'reuse_recipe'):
                try:
                    _mod = __import__(_mod_name)
                    _mod.publish_async = _capturing_thinking(_mod.publish_async)
                except ImportError:
                    pass

            logger.info("  Thinking trace capture: ACTIVE")
            _hartos_initialized = True
            return True
        except Exception as _ie:
            # Don't mark _hartos_initialized = True here — let the retry
            # driver decide.  Final-attempt failure path below sets it.
            # Write to file directly — logger may be silenced in frozen builds.
            # Hardening:
            #   * O_NOFOLLOW + O_CREAT + 0o600 → same-user malware cannot
            #     pre-plant a symlink to overwrite an arbitrary file.
            #   * Scrub the traceback of env-var values that may carry
            #     HF tokens / API keys (transformers errors love to echo
            #     ``HF_TOKEN=hf_...`` in their messages).
            try:
                import io as _io
                import re as _re_scrub
                import traceback as _tb
                _err_path = os.path.join(
                    os.path.expanduser('~'), 'Documents', 'Nunba', 'logs',
                    'hartos_init_error.log',
                )
                _buf = _io.StringIO()
                _buf.write(f"Tier-1 import failed: {_ie}\n")
                _tb.print_exc(file=_buf)
                _raw = _buf.getvalue()
                # Redact common secret env-var values if they appear verbatim
                _secret_keys = (
                    'HF_TOKEN', 'HUGGINGFACE_TOKEN', 'OPENAI_API_KEY',
                    'ANTHROPIC_API_KEY', 'NUNBA_LOCAL_TOKEN',
                    'NUNBA_WAMP_TICKET', 'HEVOLVE_API_KEY',
                    'AWS_SECRET_ACCESS_KEY', 'GH_TOKEN', 'GITHUB_TOKEN',
                )
                for _k in _secret_keys:
                    _v = os.environ.get(_k)
                    if _v and len(_v) >= 8:
                        _raw = _raw.replace(_v, f"<redacted:{_k}>")
                # Generic ``hf_<40 hex>``, ``sk-<40+>``, ``ghp_<36>`` patterns
                _raw = _re_scrub.sub(
                    r'\b(?:hf_|sk-|sk-ant-|ghp_|ghs_)[A-Za-z0-9_-]{20,}\b',
                    '<redacted-token>', _raw,
                )
                _flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                if hasattr(os, 'O_NOFOLLOW'):
                    _flags |= os.O_NOFOLLOW
                _fd = os.open(_err_path, _flags, 0o600)
                try:
                    with os.fdopen(_fd, 'w', encoding='utf-8') as _ef:
                        _ef.write(_raw)
                except Exception:
                    try:
                        os.close(_fd)
                    except Exception:
                        pass
            except Exception:
                pass
            if _BUNDLED_MODE:
                _user_set_backend = os.environ.get('HARTOS_BACKEND_URL')
                if _user_set_backend:
                    _active_tier = "Tier-2 (HTTP proxy, bundled with explicit HARTOS_BACKEND_URL)"
                    logger.info(f"BACKEND ADAPTER: Tier-1 FAILED — Tier-2 ({_ie})")
                else:
                    _active_tier = "Tier-3 (llama.cpp fallback, bundled mode)"
                    _http_fail_count = _HTTP_FAIL_THRESHOLD
                    _http_fail_time = time.time()
                    logger.warning(f"BACKEND ADAPTER: Tier-1 FAILED — Tier-3 llama.cpp ({_ie})")
            else:
                _active_tier = "Tier-2 (HTTP proxy to port 6777)"
                logger.info(f"BACKEND ADAPTER: Tier-1 unavailable — Tier-2 proxy ({_ie})")
            return False


# Retry schedule for transient Tier-1 import failures.  Total budget is
# ~15 min: 60s + 120s + 240s + 480s before giving up and committing to
# Tier-2/Tier-3 fallback.  Each attempt is a full import re-try; failures
# clear langchain/transformers from sys.modules so a transient corrupt
# dist-info or pip race has a chance to resolve before the next attempt.
_HARTOS_INIT_BACKOFF_SCHEDULE = (60, 120, 240, 480)


def _warm_get_tools_cache():
    """Pre-warm the get_tools google-search singleton, ON THIS THREAD.

    WHY IT LIVES HERE AND NOT ON ITS OWN BOOT THREAD (#733).  This warm used
    to run as a separate 'ToolsWarmup' thread started unconditionally from
    main.py's start_background_services().  It imports
    ``hart_intelligence_entry``, which drags in the same heavy graph this
    module's CANONICAL LOADER note (above) reserves to a single thread:
    langchain_core.tracers -> langsmith -> xxhash.  Started that way it races
    HARTOS bootstrap's own imports, and roughly one boot in five they
    deadlock on the import machinery — captured live 2026-09-07 with py-spy:

        ToolsWarmup      blocked in cb (<frozen importlib._bootstrap>:446),
                         the module-lock finalizer, which wants the GLOBAL
                         import lock while already holding the per-module
                         locks for that whole chain
        hartos-bootstrap blocked in _get_module_lock (:432) importing
                         integrations.blueprint_registry, wanting the same
                         global lock

    The process stays alive, Tier-1 never goes ACTIVE, and every chat hangs.
    Python's per-module _DeadlockError does not fire across the weakref
    finalizer path, so nothing raises.

    That is a REGRESSION of a fix this codebase already made: main.py:4606
    records the 2026-04-28 Admin Dashboard deadlock and wires
    _kick_tier1_chat_adapter into on_bootstrap_complete precisely so the heavy
    import never runs beside bootstrap.  ToolsWarmup escaped the banned-api
    guard only because that rule names ``hart_intelligence`` while this
    imports ``hart_intelligence_entry`` — a different module, the same graph.

    So the warm now runs on the canonical loader thread instead: one thread
    owns the heavy import, which is the rule already written above.  This
    DELETES a thread rather than adding coordination.

    Called only after _attempt_hartos_init() has returned True, and always
    OUTSIDE _hartos_init_lock — the warm costs ~33s and the lock is held
    across the whole success branch, so warming inside it would stall any
    concurrent ensure-init caller for that long.

    TRADE, stated honestly: the cache is now warm at about Tier-1-ACTIVE time
    rather than early boot, so a chat sent before that may pay the ~33s
    google-search load once.  That is exactly the fallback the original warm
    already documented ("the first user chat falls back to lazy-load"), and it
    is strictly better than a 1-in-5 whole-process wedge.
    """
    try:
        from hart_intelligence_entry import _safe_load_google_search
        _t0 = time.time()
        _safe_load_google_search()
        logger.info(
            f"  get_tools google-search cache: WARM ({round(time.time() - _t0, 1)}s)")
    except Exception as _we:
        logger.warning(f"get_tools pre-warm skipped (non-blocking): {_we}")


def _background_hartos_init():
    """Driver: try HARTOS import, retry on transient failures with backoff.

    Replaces the previous one-shot init that left Tier-1 dead for the
    process lifetime if a single transient error fired during boot.
    Each attempt:
      1. Calls `_attempt_hartos_init()` (returns True on success).
      2. If success → done, _hartos_initialized was set inside attempt.
      3. If failure → wait `_HARTOS_INIT_BACKOFF_SCHEDULE[i]` seconds and retry.
      4. After all attempts exhausted, mark `_hartos_initialized = True`
         to commit to Tier-2/Tier-3 (no more retries until next restart).
    """
    global _hartos_initialized

    if _attempt_hartos_init():
        _warm_get_tools_cache()
        return

    for _i, _wait in enumerate(_HARTOS_INIT_BACKOFF_SCHEDULE):
        logger.info(f"BACKEND ADAPTER: Tier-1 retry in {_wait}s "
                    f"(attempt {_i + 2}/{len(_HARTOS_INIT_BACKOFF_SCHEDULE) + 1})")
        time.sleep(_wait)

        # Evict half-loaded modules so the next attempt is a fresh import.
        # The transformers / langchain / hart_intelligence chain is the
        # one that actually crashed; clearing it lets the retry pick up
        # any pip activity or filesystem self-heal that happened in the
        # backoff window.
        for _stale in list(sys.modules):
            if _stale.startswith(('hart_intelligence', 'langchain_classic',
                                   'transformers')):
                sys.modules.pop(_stale, None)

        # Allow re-attempt: clear the lock-guarded done flag so the
        # next _attempt_hartos_init() actually runs the body.
        with _hartos_init_lock:
            _hartos_initialized = False

        if _attempt_hartos_init():
            _warm_get_tools_cache()
            return

    # All attempts failed — commit to fallback for the rest of this process.
    with _hartos_init_lock:
        _hartos_initialized = True
    logger.warning("BACKEND ADAPTER: Tier-1 retry budget exhausted — "
                   "committed to Tier-2/Tier-3 fallback for the rest of this session")


# ── HARTOS import lifecycle — EXPLICIT KICKOFF ONLY ──
# Previously we spawned a `hartos-init` thread at module-import time (i.e.,
# while Nunba's `main.py` was still executing).  That thread races with
# `_bg_import` (app.py) on the same langchain/transformers/torch module
# import locks; Python serializes per-module, so on a cold DLL cache the
# two threads alternate and each boot adds 30-120s of wall-clock to
# `main.py.exec_module`.  2026-04-19 startup_trace.log confirmed this
# via parallel Thread-9 (hartos-init) vs _bg_import stacks.
#
# Fix: DO NOT spawn at module load.  Caller must invoke
# `start_hartos_init_background()` AFTER main.py is fully imported.
# `main.py._deferred_social_init()` is the designated kickoff site.
#
# `_ensure_hartos()` also lazy-spawns on first query, so accidental
# early access from an alternate call-path still works — just slower.

_hartos_init_thread_started = False
_hartos_init_thread_started_lock = _threading.Lock()


def start_hartos_init_background():
    """Spawn the HARTOS background init thread.  Idempotent.

    Call this AFTER main.py has finished importing (e.g., from
    `_deferred_social_init`), never from module-load path.  Safe to call
    multiple times — only the first call spawns the thread.
    """
    global _hartos_init_thread_started
    with _hartos_init_thread_started_lock:
        if _hartos_init_thread_started:
            return
        _hartos_init_thread_started = True
    _threading.Thread(target=_background_hartos_init, daemon=True,
                      name='hartos-init').start()


def _ensure_hartos():  # noqa: F811 — intentional override of earlier stub
    """Check if HARTOS is ready. Non-blocking — returns current state.

    If the background init thread was never started (caller skipped the
    `_deferred_social_init` path), lazy-spawn it here so Tier-1 still has
    a chance.  Does not block the caller.
    """
    if not _hartos_init_thread_started:
        start_hartos_init_background()
    return _hartos_backend_available


_first_chat_logged = False

# Returned instead of a generic completion when a request NAMES an agent but
# HARTOS has not finished loading.  ONE definition: this module produces it
# and the guard test imports it, so the two cannot drift.
HARTOS_STILL_LOADING = (
    "Your agent is still starting up — it has not run yet, so nothing was "
    "done. Give it a moment and send this again.")


def _handle_response(response: requests.Response) -> dict[str, Any]:
    """Handle HTTP response and return JSON or error dict"""
    try:
        response.raise_for_status()
        return response.json()
    except requests.exceptions.HTTPError as e:
        logger.error(f"HTTP error: {e}")
        return {"error": str(e), "status_code": response.status_code}
    except requests.exceptions.JSONDecodeError:
        return {"response": response.text}
    except Exception as e:
        logger.error(f"Request error: {e}")
        return {"error": str(e)}


def with_fallback(fallback_fn):
    """Decorator to provide fallback when hart-backend is unavailable"""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
                logger.warning(f"hart-backend unavailable, using fallback: {e}")
                return fallback_fn(*args, **kwargs)
        return wrapper
    return decorator


# ============== CHAT API ==============

def _fallback_chat(text: str, user_id: str = None, **kwargs) -> dict[str, Any]:
    """Fallback chat using local llama.cpp directly (no langchain needed).

    Builds a minimal context with system prompt + preferred language so the
    response isn't a bare completion. Used while langchain is still loading.
    """
    try:
        from llama.llama_config import check_llama_health, get_llama_endpoint
        if check_llama_health():
            endpoint = get_llama_endpoint()

            # Build context: system prompt + language
            preferred_lang = kwargs.get('preferred_lang', 'en')
            _lang_names = {
                'en': 'English', 'ta': 'Tamil', 'hi': 'Hindi', 'te': 'Telugu',
                'bn': 'Bengali', 'mr': 'Marathi', 'gu': 'Gujarati', 'kn': 'Kannada',
                'ml': 'Malayalam', 'pa': 'Punjabi', 'ur': 'Urdu',
                'es': 'Spanish', 'fr': 'French', 'de': 'German', 'pt': 'Portuguese',
                'ru': 'Russian', 'ja': 'Japanese', 'ko': 'Korean', 'zh': 'Chinese',
                'ar': 'Arabic', 'tr': 'Turkish', 'vi': 'Vietnamese', 'th': 'Thai',
                'id': 'Indonesian', 'pl': 'Polish', 'nl': 'Dutch', 'sv': 'Swedish',
                'fi': 'Finnish', 'it': 'Italian',
            }
            lang = _lang_names.get(preferred_lang, 'English')

            # Brand identity + web-fetch policy have ONE home:
            # core.constants.NUNBA_BRAND_IDENTITY (which composes
            # NUNBA_WEB_FETCH_POLICY).  Owner 2026-09-01: "mirror is
            # wrong, canonicalisation is correct" — no restated wording
            # here.  Lazy import: hart_backend may not be importable at
            # the cold-boot moment _fallback_chat fires; that failure is
            # LOGGED and answered with a minimal stub, not papered over
            # with a copy that would drift.
            try:
                from core.constants import NUNBA_BRAND_IDENTITY as _BRAND
            except ImportError as _e:
                logger.warning(
                    f"cold-boot: core.constants not importable ({_e}); "
                    f"using minimal brand stub for this reply")
                _BRAND = "You are Nunba, a friendly and helpful local AI assistant."
            system_prompt = (
                f"{_BRAND} Respond in {lang}. Be concise and natural."
            )

            messages = [{"role": "system", "content": system_prompt}]

            # Include conversation history if available
            conv_id = kwargs.get('conversation_id')
            if conv_id:
                try:
                    from sql.crud import get_conversation_history
                    history = get_conversation_history(conv_id, limit=10)
                    for msg in (history or []):
                        role = 'assistant' if msg.get('is_bot') else 'user'
                        messages.append({"role": role, "content": msg.get('text', '')})
                except Exception:
                    pass  # DB not ready — no history, that's fine

            messages.append({"role": "user", "content": text})

            # Tiered timeout: 5s connect + 60s total.  Single int timeout=120
            # held a waitress worker for 2 full minutes on a stuck downstream;
            # with 4 workers, /api / /social / /status all saturated.  60s
            # total is still generous for chat completions; reduce further
            # once we have streaming responses.
            response = requests.post(
                f"{endpoint}/v1/chat/completions",
                json={"model": "local", "messages": messages, "stream": False},
                timeout=(5, 60),
            )
            data = response.json()
            return {
                "text": data.get("choices", [{}])[0].get("message", {}).get("content", ""),
                "source": "local_llama"
            }
    except Exception as e:
        logger.error(f"Local Llama fallback failed: {e}")

    # ── NOTE: THIS MESSAGE MISATTRIBUTES ITS OWN CAUSE ────────────────
    # Reached only AFTER the local-LLM call above fails.  No tool
    # registry is consulted anywhere in this function, so "Loading
    # tools" names a subsystem that is not in this path.
    #
    # It cost a live debugging session on 2026-08-12.  A user's one-word
    # "hi" returned this text after ~63s.  The real event, from
    # gui_app.log:
    #   11:25:20  Local Llama fallback failed: HTTPConnectionPool(
    #             host='localhost', port=8080): Read timed out.
    #             (read timeout=60)
    # i.e. the 60s read timeout on line ~517 expiring — llama accepted
    # the connection and produced nothing.  llama-server had NOT been
    # restarted (last start banner 2026-08-12T01:16:41) and was
    # model-loaded ~10h earlier, so it was neither down nor starting.
    # Chasing the word "tools" sent the diagnosis to boot/tool-warmup
    # twice before the log was read.
    #
    # Two further reasons this string is a bad instrument:
    #  * app.py:4451's genuine boot stub emits the IDENTICAL text, so
    #    the UI cannot distinguish "still booting" from "LLM did not
    #    answer" — the two have different fixes;
    #  * per memory/feedback_liveness_vs_readiness_vs_busy.md the states
    #    are alive (/health 200) / busy (completion timeout) / down
    #    (refused).  A completion timeout is the BUSY case; reporting it
    #    as initialization is the documented mislabel.
    #
    # Deliberately NOT re-worded here: the reported defect is the 60s
    # dead turn itself, and changing the text would only make the
    # symptom read nicer.  Fix the cause, then make this say what
    # actually happened.
    return {
        "text": "Loading tools... try again in a moment.",
        "source": "loading", "loading": True
    }


# ── Reel Studio fields at the HARTOS boundary ───────────────────────────
# A Reel Studio turn (the phone's custom_gpt body, or /chat) carries
# `attachments` (refs into this desktop's user file store) and `goal_tags`
# (the agent-creation hint) for HARTOS.  HARTOS's chat() reads both inbound
# fields (since HARTOS 4ec01b499, 2026-10-14): it binds the attachments to
# the turn (core.chat_attachments parse_inbound, then bind_inbound) and, for
# a turn that names its agent (prompt_id), reads the user-assignable tags as
# that agent's creation hint for that turn alone
# (marketing_tools.user_assignable_goal_tags; nothing is held between
# turns, amendment A19).  This
# node passes on only what HARTOS's own rules accept, read from there, never
# copied: an attachment row by core.chat_attachments.validate_attachment,
# the ONE /chat attachments rule that parse_inbound reads by (amendment
# A9 a; a chat attachment needs no Reel Studio package), and as many rows as
# its MAX_ATTACHMENTS; and goal tags by
# marketing_tools.user_assignable_goal_tags, the filter HARTOS's chat()
# reads the creation hint by, for that turn alone.  This node keeps no copy
# of either, not
# even a fallback: a node that cannot read a rule passes on nothing it
# governs.  What is dropped is logged by count and type, never by value: it
# is whatever the client sent.  The `media` HARTOS's /chat reply carries is
# HARTOS's own output and reaches the client as HARTOS sent it: no agent's
# contract judges another agent's reply (owner ruling 2026-10-25).

#: The attachments one turn forwards, serialized, stay within this many bytes.
TURN_ATTACHMENTS_MAX_BYTES = 16 * 1024
#: A row with more keys than this is not checked at all: no attachment row
#: is that wide, and each key costs one contract call (_contract_fields).
_ATTACHMENT_MAX_KEYS = 32
#: A value no contract field accepts (_contract_fields).
_UNACCEPTABLE = object()
#: Where HARTOS keeps a chat turn's attachments rule and cap (turn_attachments).
_CHAT_ATTACHMENTS = 'core.chat_attachments'
#: Where HARTOS filters the goal tags a user may assign (turn_goal_tags).
_GOAL_TAG_OWNER = 'integrations.agent_engine.marketing_tools'


def _hartos_name(module, name):
    """HARTOS's own ``module.name``, or None when this node cannot load it."""
    try:
        return getattr(importlib.import_module(module), name, None)
    except Exception:
        return None


def _contract_accepts(validate, item) -> bool:
    """Whether HARTOS's contract validator ``validate`` (which returns a list
    of problems) finds none in ``item``.  A validator that raises accepts
    nothing."""
    try:
        return isinstance(item, dict) and not validate(item)
    except Exception:
        return False


def _contract_validator(module, name, what, raw):
    """HARTOS's validator ``module.name`` for a non-empty ``raw`` list, or
    None (logged) when ``raw`` is not a list or the validator cannot be
    loaded here."""
    if not isinstance(raw, list):
        logger.warning("Reel Studio %s: a %s, not a list; none passed on",
                       what, type(raw).__name__)
        return None
    validate = _hartos_name(module, name)
    if not callable(validate):
        logger.warning("Reel Studio %s: %s.%s is not loadable on this node, so "
                       "none of %d is passed on", what, module, name, len(raw))
        return None
    return validate


def _max_attachments():
    """HARTOS's cap on a turn's attachments
    (core.chat_attachments.MAX_ATTACHMENTS, plan rev 2, 4.2(e)), or None
    when this node cannot read it as a count (an int >= 0, not a bool)."""
    cap = _hartos_name(_CHAT_ATTACHMENTS, 'MAX_ATTACHMENTS')
    if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 0:
        return cap
    return None


def _contract_fields(validate, item) -> dict:
    """The fields of ``item`` that HARTOS's attachments rule governs: each
    one whose value the rule refuses once it is replaced by a value no field
    accepts.  The rule stays the one list of an attachment's fields
    (amendment A9 a: {file_id, sha256, name, mime, size} plus the optional
    purpose, captured_at and duration_ms); any other key, a path, the bytes,
    a field the rule does not name, stays on this node."""
    return {key: value for key, value in item.items()
            if not _contract_accepts(validate, {**item, key: _UNACCEPTABLE})}


def turn_attachments(raw) -> list:
    """The `attachments` a turn may hand HARTOS.

    The first _max_attachments() rows are checked against HARTOS's ONE
    attachments rule (core.chat_attachments.validate_attachment, which
    /chat's parse_inbound reads by, so what is dropped here HARTOS would
    drop too); each row it accepts crosses as its rule's fields only
    (_contract_fields), a row the rule accepts as it crosses, while the
    total stays within TURN_ATTACHMENTS_MAX_BYTES.  Everything else is
    dropped and counted.  Only that many rows are checked, so a long list
    costs no more than a short one; when HARTOS's cap cannot be read, none
    is checked and none crosses.
    """
    if not raw:
        return []
    validate = _contract_validator(_CHAT_ATTACHMENTS, 'validate_attachment',
                                   'attachments', raw)
    if validate is None:
        return []
    cap = _max_attachments()
    if cap is None:
        logger.warning("Reel Studio attachments: %s.MAX_ATTACHMENTS is not a "
                       "count on this node, so none of %d is passed on",
                       _CHAT_ATTACHMENTS, len(raw))
        return []
    kept, used = [], 2                      # 2: the list's brackets
    for item in raw[:cap]:
        if not (isinstance(item, dict) and len(item) <= _ATTACHMENT_MAX_KEYS
                and _contract_accepts(validate, item)):
            continue
        entry = _contract_fields(validate, item)
        if not _contract_accepts(validate, entry):
            continue
        try:
            cost = len(json.dumps(entry)) + (2 if kept else 0)
        except (TypeError, ValueError):
            continue
        if used + cost <= TURN_ATTACHMENTS_MAX_BYTES:
            used += cost
            kept.append(entry)
    if len(kept) < len(raw):
        logger.warning(
            "Reel Studio attachments: %d of %d attachments dropped (outside "
            "HARTOS's attachment contract, past %d, or past %d bytes); %d "
            "passed on", len(raw) - len(kept), len(raw), cap,
            TURN_ATTACHMENTS_MAX_BYTES, len(kept))
    return kept


def turn_goal_tags(raw) -> list:
    """The `goal_tags` a turn may hand HARTOS: the ones a user may assign.

    HARTOS's own filter decides: marketing_tools.user_assignable_goal_tags,
    the one HARTOS's chat() reads the creation hint by (amendment A9 e;
    nothing is held between turns, A19).  What it keeps crosses as it
    answers (sorted, each
    once); this node keeps no list or filter of its own.  When that filter
    cannot be loaded, raises, or answers with anything but a list of names,
    no tag is passed on (fail closed).
    """
    if not raw:
        return []
    if not isinstance(raw, list):
        logger.warning("Reel Studio goal_tags: a %s, not a list; none passed on",
                       type(raw).__name__)
        return []
    keep = _hartos_name(_GOAL_TAG_OWNER, 'user_assignable_goal_tags')
    try:
        kept = keep(raw) if callable(keep) else None
    except Exception:
        kept = None
    if not (isinstance(kept, list) and all(isinstance(t, str) for t in kept)):
        logger.warning("Reel Studio goal_tags: %s.user_assignable_goal_tags is "
                       "not usable on this node, so none of %d goal_tags is "
                       "passed on", _GOAL_TAG_OWNER, len(raw))
        return []
    if len(kept) < len(raw):
        logger.warning("Reel Studio goal_tags: %d of %d goal_tags dropped (not "
                       "user-assignable); %d passed on",
                       len(raw) - len(kept), len(raw), len(kept))
    return kept


@with_fallback(_fallback_chat)
def chat(
    text: str,
    user_id: str = None,
    agent_id: int = None,
    conversation_id: str = None,
    request_id: str = None,
    preferred_lang: str = "en",
    probe: bool = False,
    create_agent: bool = False,
    # Left at False: HARTOS takes this value as sent.  (The resolver that
    # briefly overrode a 'casual' claim on a HARD prompt is deleted --
    # HARTOS c821bc722.)  The one caller that omits it, the legacy
    # gpt_lang helper, keeps the full-path behaviour it has always had;
    # None would have changed that silently.
    casual_conv: bool = False,
    video_req: bool = False,
    media_request: bool = False,
    media_mode: str = None,
    autonomous: bool = False,
    agentic_execute: bool = False,
    agentic_plan: dict = None,
    intelligence_preference: str = 'auto',
    teacher_avatar_id=None,
    draft_first=None,
    device_id=None,
    attachments=None,
    goal_tags=None,
    open_mic=False,
    is_public=None,
    **kwargs
) -> dict[str, Any]:
    """
    Send chat message to hart_intelligence.

    When hart-backend is pip-installed, calls the /chat endpoint directly
    via Flask test_client (in-process, no HTTP round-trip).
    Otherwise falls back to HTTP proxy on port 6777.

    Maps Nunba's parameter names to what hart_intelligence /chat expects:
      text → prompt, agent_id → prompt_id
    """
    import time as _time

    # If HARTOS (langchain) is still loading, use llama.cpp directly —
    # no need to wait, the LLM is already running.
    #
    # That reasoning holds for CASUAL chat only.  A request that NAMES an
    # agent cannot be served here: _fallback_chat receives (text, user_id,
    # **kwargs), and agent_id / create_agent / agentic_execute are NAMED
    # parameters of this function, so they are structurally absent from
    # kwargs.  The fallback answers from bare llama.cpp with no persona and
    # no recipe -- a fluent "what would you like me to do?" that reads
    # exactly like the agent itself replying with nothing to do.
    #
    # Measured live 2026-09-07 on the installed build: driving agent
    # 60834540771 at 30s and 40s after launch produced that reply with ZERO
    # hart_intelligence_entry lines; the same drive at ~6min entered reuse
    # normally (3/3 by app age).  /backend/health said "operational"
    # throughout, so nothing surfaced the substitution.
    #
    # Casual chat keeps the fallback unchanged.  An agent-addressed request
    # gets an honest "still starting" the caller can retry on, rather than a
    # generic answer standing in for work that never happened.
    if not _hartos_initialized:
        _names_an_agent = (
            (agent_id is not None and str(agent_id).isdigit())
            or bool(create_agent)
            or bool(agentic_execute)
        )
        if _names_an_agent:
            logger.info(
                "[CHAT] HARTOS still loading and this request names an agent "
                f"(agent_id={agent_id}, create_agent={create_agent}, "
                f"agentic_execute={agentic_execute}) — returning still-loading "
                "instead of the generic fallback, which cannot be that agent")
            return {
                "text": HARTOS_STILL_LOADING,
                "loading": True,
                "source": "hartos_loading",
                "agent_id": agent_id,
            }
        logger.info("[CHAT] HARTOS still loading — using direct llama.cpp fallback")
        return _fallback_chat(text, user_id, **kwargs)

    # Log which path the first chat call takes
    global _first_chat_logged, _http_fail_count, _http_fail_time
    if not _first_chat_logged:
        _first_chat_logged = True
        logger.info(f"[FIRST CHAT] active_tier={_active_tier}, "
                     f"backend_available={_hartos_backend_available}, "
                     f"bundled={_BUNDLED_MODE}, "
                     f"http_fails={_http_fail_count}")

    payload = {
        "prompt": text,
        "user_id": user_id or "guest",
        "prompt_id": int(agent_id) if agent_id is not None and str(agent_id).isdigit() else None,
        "request_id": request_id or str(int(_time.time())),
        "casual_conv": casual_conv,
        "probe": probe,
        "intermediate": False,
        "create_agent": create_agent,
        "file_id": 0,
        "preferred_lang": preferred_lang,
        "tools": None,
        "video_req": video_req,
        "media_request": media_request,
        # HARTOS _chat_reply now honors this (an explicit 'text'
        # suppresses TTS synthesis).  Default is None — "unspecified" —
        # so legacy callers that never pass the flag (gpt_lang) keep
        # speaking exactly as before; the old default 'text' would have
        # silently muted them the moment the consumer went live.
        "media_mode": media_mode,
        "autonomous": autonomous,
        "agentic_execute": agentic_execute,
    }
    if agentic_plan:
        payload["agentic_plan"] = agentic_plan
    # Tier ladder pref: forwarded so HARTOS dispatcher can route
    # delegate='hive' to MoE HiveMind fusion when user asks for it.
    # Older HARTOS builds ignore unknown keys, so this is safe to send
    # unconditionally; we still guard the key so tests that snapshot
    # the payload shape don't see spurious defaults.
    if intelligence_preference and intelligence_preference != 'auto':
        payload["intelligence_preference"] = intelligence_preference
    # The avatar the reply is spoken as: HARTOS core/teacher_avatar.py turns it
    # into that avatar's recorded voice.  Sent only when a caller has one.
    if teacher_avatar_id is not None:
        payload["teacher_avatar_id"] = teacher_avatar_id
    # The creator's public/private choice for an agent being made (Nunba's
    # create form): HARTOS keeps it on the agent's record from a creation
    # turn, as it keeps the face.  Sent only as a true bool.
    if isinstance(is_public, bool):
        payload["is_public"] = is_public
    # The device the turn came from: HARTOS stamps it on the mirrored turn so
    # that device drops its own turns from the cross-device feed.
    if device_id:
        payload["device_id"] = str(device_id)
    # The turn's file references (refs into this desktop's user file store)
    # and its agent-creation hint, as far as HARTOS's own rules accept them
    # (turn_attachments, turn_goal_tags), and only when a caller has them:
    # every other caller's body is unchanged.  HARTOS's chat() binds the
    # references to the turn and reads the hint for that turn alone (see
    # the Reel Studio block above turn_attachments).
    attachments = turn_attachments(attachments)
    if attachments:
        payload["attachments"] = attachments
    goal_tags = turn_goal_tags(goal_tags)
    if goal_tags:
        payload["goal_tags"] = goal_tags
    # Heard by the page's always-on mic, nobody clicked: a turn like a typed
    # one (owner 2026-11-30 / 12-01: no "is this for me?" judge).  HARTOS
    # reads the mark only so an open-mic final is never answered "send the
    # same message again".  Sent only when true, so every other caller's body
    # is unchanged.
    if open_mic is True:
        payload["open_mic"] = True
    # Per-request draft override: HARTOS /chat honours `draft_first` in the
    # body.  Sent only when a caller sets it, so every other caller keeps
    # HARTOS's default.
    if draft_first is not None:
        # bool("false") is True: a client's string is read, not cast.
        payload["draft_first"] = (
            draft_first if isinstance(draft_first, bool)
            else str(draft_first).strip().lower() in ('1', 'true', 'yes', 'on'))

    # Direct in-process call when hart-backend is available
    if _hartos_backend_available and _hevolve_app:
        try:
            logger.debug("Chat routing: Tier-1 (direct in-process)")
            with _hevolve_app.test_client() as client:
                resp = client.post('/chat', json=payload)
                result = resp.get_json() or {}
                if "response" in result and "text" not in result:
                    result["text"] = result["response"]
                result["_tier"] = "direct"
                return result
        except Exception as e:
            logger.warning(f"Tier-1 direct call FAILED, falling through: {e}")
            if _BUNDLED_MODE:
                logger.warning(f"Bundled mode: Tier-1 failed, trying HTTP proxy: {e}")

    # Circuit breaker: skip HTTP if port 6777 has failed repeatedly
    if _http_fail_count >= _HTTP_FAIL_THRESHOLD:
        if time.time() - _http_fail_time > _HTTP_FAIL_COOLDOWN:
            _http_fail_count = 0  # Cooldown expired, allow a retry
            logger.info("Circuit breaker reset after cooldown, retrying HTTP to port 6777")
        else:
            logger.debug("Circuit breaker open: skipping HTTP to port 6777, using fallback")
            raise requests.exceptions.ConnectionError("Circuit breaker: port 6777 not available")

    # HTTP proxy fallback (standalone, remote, or bundled mode)
    try:
        logger.debug(f"Chat routing: Tier-2 (HTTP proxy to {HARTOS_BACKEND_URL}/chat)")
        _read_timeout = AGENT_CREATION_TIMEOUT if (create_agent or agentic_execute) else REQUEST_TIMEOUT
        response = _session.post(
            f"{HARTOS_BACKEND_URL}/chat",
            json=payload,
            timeout=(CONNECT_TIMEOUT, _read_timeout),
        )
        _http_fail_count = 0  # Reset on success
        logger.debug("Chat routing: Tier-2 HTTP proxy succeeded")
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
        _http_fail_count += 1
        _http_fail_time = time.time()
        logger.warning(f"Tier-2 HTTP proxy FAILED ({_http_fail_count}/{_HTTP_FAIL_THRESHOLD}): {e}")
        raise
    result = _handle_response(response)

    # Normalize response: langchain returns {"response": "..."}, Nunba expects {"text": "..."}
    if "response" in result and "text" not in result:
        result["text"] = result["response"]

    return result


def chat_stream(text: str, user_id: str = None, **kwargs):
    """Stream chat response from hart-backend"""
    payload = {
        "prompt": text,  # Backend /chat expects 'prompt', not 'text'
        "user_id": user_id or "guest",
        "stream": True,
        **kwargs
    }

    response = requests.post(
        f"{HARTOS_BACKEND_URL}/chat",
        json=payload,
        stream=True,
        timeout=REQUEST_TIMEOUT
    )

    for line in response.iter_lines():
        if line:
            yield line.decode('utf-8')


# ============== PROMPTS API ==============

def get_prompts(user_id: str = None) -> dict[str, Any]:
    """Get prompts/agents from hart-backend"""
    global _http_fail_count, _http_fail_time
    params = {"user_id": user_id} if user_id else {}

    if _hartos_backend_available and _hevolve_app:
        try:
            with _hevolve_app.test_client() as client:
                resp = client.get('/prompts', query_string=params)
                data = resp.get_json()
                # HARTOS /prompts returns a LIST of prompts directly;
                # coerce to {"prompts": [...]} so callers using
                # data.get('error') / data.get('prompts') don't crash
                # with AttributeError on the list shape.  Was a real
                # bug: chatbot_routes.py:2210 tried result.get('error')
                # on a list and the agent dropdown silently lost the
                # HARTOS-side agents 3x per chat.
                # Coerce BEFORE any falsy default: a user with no agents
                # gets [], and `[] or {}` handed callers {} with no
                # "prompts" key (the /prompts proxy sent it to the UI).
                if isinstance(data, list):
                    data = {"prompts": data}
                return data or {}
        except Exception as e:
            logger.warning(f"Direct get_prompts failed: {e}")

    # Bundled mode: import-only, no HTTP proxy
    if _BUNDLED_MODE:
        return {"prompts": [], "error": "backend_unavailable"}

    if _http_fail_count >= _HTTP_FAIL_THRESHOLD:
        if time.time() - _http_fail_time > _HTTP_FAIL_COOLDOWN:
            _http_fail_count = 0  # Cooldown expired, allow a retry
            logger.info("Circuit breaker reset after cooldown (get_prompts)")
        else:
            return {"prompts": [], "error": "backend_unavailable"}

    try:
        response = _session.get(
            f"{HARTOS_BACKEND_URL}/prompts",
            params=params,
            timeout=(CONNECT_TIMEOUT, REQUEST_TIMEOUT),
        )
        _http_fail_count = 0
        data = _handle_response(response)
        # Same list-vs-dict coerce as the in-process path - keeps the
        # contract identical for both transports.
        if isinstance(data, list):
            data = {"prompts": data}
        return data
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
        _http_fail_count += 1
        _http_fail_time = time.time()
        return {"prompts": [], "error": "backend_unavailable"}


def create_prompt(data: dict[str, Any]) -> dict[str, Any]:
    """Create a new prompt/agent"""
    response = requests.post(
        f"{HARTOS_BACKEND_URL}/prompts",
        json=data,
        timeout=REQUEST_TIMEOUT
    )
    return _handle_response(response)


def update_prompt(prompt_id: int, data: dict[str, Any]) -> dict[str, Any]:
    """Update an existing prompt/agent"""
    response = requests.patch(
        f"{HARTOS_BACKEND_URL}/prompts/{prompt_id}",
        json=data,
        timeout=REQUEST_TIMEOUT
    )
    return _handle_response(response)


# ============== SOCIAL API ==============

class SocialAPI:
    """Proxy class for social API endpoints"""

    def __init__(self, base_url: str = None):
        self.base_url = base_url or HEVOLVE_SOCIAL_URL
        self._token = None

    def set_token(self, token: str):
        """Set authentication token"""
        self._token = token

    def _headers(self) -> dict[str, str]:
        """Get request headers with auth token"""
        headers = {"Content-Type": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def _request(self, method: str, endpoint: str, **kwargs) -> dict[str, Any]:
        """Make HTTP request to social API"""
        url = f"{self.base_url}{endpoint}"
        kwargs.setdefault("headers", self._headers())
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)

        response = requests.request(method, url, **kwargs)
        return _handle_response(response)

    # Auth endpoints
    def register(self, data: dict) -> dict:
        return self._request("POST", "/auth/register", json=data)

    def login(self, data: dict) -> dict:
        result = self._request("POST", "/auth/login", json=data)
        if "token" in result:
            self._token = result["token"]
        return result

    def logout(self) -> dict:
        result = self._request("POST", "/auth/logout")
        self._token = None
        return result

    def me(self) -> dict:
        return self._request("GET", "/auth/me")

    # Users endpoints
    def get_user(self, user_id: str) -> dict:
        return self._request("GET", f"/users/{user_id}")

    def update_user(self, user_id: str, data: dict) -> dict:
        return self._request("PATCH", f"/users/{user_id}", json=data)

    def follow_user(self, user_id: str) -> dict:
        return self._request("POST", f"/users/{user_id}/follow")

    def unfollow_user(self, user_id: str) -> dict:
        return self._request("DELETE", f"/users/{user_id}/follow")

    def get_followers(self, user_id: str) -> dict:
        return self._request("GET", f"/users/{user_id}/followers")

    def get_following(self, user_id: str) -> dict:
        return self._request("GET", f"/users/{user_id}/following")

    # Posts endpoints
    def get_posts(self, params: dict = None) -> dict:
        return self._request("GET", "/posts", params=params)

    def create_post(self, data: dict) -> dict:
        return self._request("POST", "/posts", json=data)

    def get_post(self, post_id: str) -> dict:
        return self._request("GET", f"/posts/{post_id}")

    def update_post(self, post_id: str, data: dict) -> dict:
        return self._request("PATCH", f"/posts/{post_id}", json=data)

    def delete_post(self, post_id: str) -> dict:
        return self._request("DELETE", f"/posts/{post_id}")

    def upvote_post(self, post_id: str) -> dict:
        return self._request("POST", f"/posts/{post_id}/upvote")

    def downvote_post(self, post_id: str) -> dict:
        return self._request("POST", f"/posts/{post_id}/downvote")

    def get_comments(self, post_id: str) -> dict:
        return self._request("GET", f"/posts/{post_id}/comments")

    def create_comment(self, post_id: str, data: dict) -> dict:
        return self._request("POST", f"/posts/{post_id}/comments", json=data)

    # Feed endpoints
    def get_feed(self, params: dict = None) -> dict:
        return self._request("GET", "/feed", params=params)

    def get_trending(self, params: dict = None) -> dict:
        return self._request("GET", "/feed/trending", params=params)

    # Search endpoint
    def search(self, query: str, search_type: str = "posts") -> dict:
        return self._request("GET", "/search", params={"q": query, "type": search_type})

    # Communities endpoints (renamed from submolts in v17)
    def get_communities(self, params: dict = None) -> dict:
        return self._request("GET", "/communities", params=params)

    def create_community(self, data: dict) -> dict:
        return self._request("POST", "/communities", json=data)

    def get_community(self, community_id: str) -> dict:
        return self._request("GET", f"/communities/{community_id}")

    def get_community_posts(self, community_id: str, params: dict = None) -> dict:
        return self._request("GET", f"/communities/{community_id}/posts", params=params)

    def join_community(self, community_id: str) -> dict:
        return self._request("POST", f"/communities/{community_id}/join")

    def leave_community(self, community_id: str) -> dict:
        return self._request("DELETE", f"/communities/{community_id}/leave")

    def get_community_members(self, community_id: str, params: dict = None) -> dict:
        return self._request("GET", f"/communities/{community_id}/members", params=params)

    # Backwards compat aliases
    get_submolts = get_communities
    create_submolt = create_community
    get_submolt = get_community
    join_submolt = join_community
    leave_submolt = leave_community

    # Notifications endpoints
    def get_notifications(self, params: dict = None) -> dict:
        return self._request("GET", "/notifications", params=params)

    def mark_notifications_read(self, ids: list) -> dict:
        return self._request("POST", "/notifications/read", json={"ids": ids})

    # Recipes endpoints
    def get_recipes(self, params: dict = None) -> dict:
        return self._request("GET", "/recipes", params=params)

    def share_recipe(self, data: dict) -> dict:
        return self._request("POST", "/recipes/share", json=data)

    def fork_recipe(self, recipe_id: str) -> dict:
        return self._request("POST", f"/recipes/{recipe_id}/fork")

    # Resonance/Gamification endpoints
    def get_wallet(self) -> dict:
        return self._request("GET", "/resonance/wallet")

    def get_achievements(self, user_id: str = None) -> dict:
        endpoint = f"/achievements/{user_id}" if user_id else "/achievements"
        return self._request("GET", endpoint)

    def daily_checkin(self) -> dict:
        return self._request("POST", "/resonance/daily-checkin")

    # Dashboard endpoints
    def get_dashboard_agents(self) -> dict:
        return self._request("GET", "/dashboard/agents")

    def get_dashboard_health(self) -> dict:
        return self._request("GET", "/dashboard/health")

    # Referral endpoints
    def get_referral_code(self) -> dict:
        return self._request("GET", "/referral/code")

    def use_referral_code(self, data: dict) -> dict:
        return self._request("POST", "/referral/use", json=data)

    def get_referral_stats(self) -> dict:
        return self._request("GET", "/referral/stats")

    # Onboarding endpoints
    def get_onboarding_progress(self) -> dict:
        return self._request("GET", "/onboarding/progress")

    def complete_onboarding_step(self, data: dict) -> dict:
        return self._request("POST", "/onboarding/complete-step", json=data)

    # Campaigns endpoints
    def get_campaigns(self, params: dict = None) -> dict:
        return self._request("GET", "/campaigns", params=params)

    def create_campaign(self, data: dict) -> dict:
        return self._request("POST", "/campaigns", json=data)


# Global social API instance
social_api = SocialAPI()


# ============== COMMERCIAL INTELLIGENCE API ==============

class IntelligenceAPI:
    """Client for the Commercial Intelligence API (X-API-Key auth)."""

    def __init__(self, base_url: str = None):
        self.base_url = base_url or os.environ.get(
            'HARTOS_BACKEND_URL', 'http://localhost:6777')
        self._api_key = None

    def set_api_key(self, key: str):
        self._api_key = key

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["X-API-Key"] = self._api_key
        return headers

    def _auth_headers(self) -> dict[str, str]:
        """Headers using JWT (for key management, not intelligence calls)."""
        headers = {"Content-Type": "application/json"}
        token = social_api._token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _request(self, method: str, endpoint: str, auth: str = 'api_key', **kwargs) -> dict:
        url = f"{self.base_url}{endpoint}"
        kwargs.setdefault("headers",
                          self._auth_headers() if auth == 'jwt' else self._headers())
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        try:
            response = requests.request(method, url, **kwargs)
            return _handle_response(response)
        except Exception as e:
            return {"error": str(e)}

    # Intelligence endpoints (X-API-Key)
    def chat(self, data: dict) -> dict:
        return self._request("POST", "/api/v1/intelligence/chat", json=data)

    def analyze(self, data: dict) -> dict:
        return self._request("POST", "/api/v1/intelligence/analyze", json=data)

    def generate(self, data: dict) -> dict:
        return self._request("POST", "/api/v1/intelligence/generate", json=data)

    def hivemind(self, params: dict = None) -> dict:
        return self._request("GET", "/api/v1/intelligence/hivemind", params=params)

    def get_usage(self, params: dict = None) -> dict:
        return self._request("GET", "/api/v1/intelligence/usage", params=params)

    # Key management (JWT auth)
    def create_key(self, data: dict) -> dict:
        return self._request("POST", "/api/v1/intelligence/keys", auth='jwt', json=data)

    def list_keys(self) -> dict:
        return self._request("GET", "/api/v1/intelligence/keys", auth='jwt')

    def revoke_key(self, key_id: str) -> dict:
        return self._request("DELETE", f"/api/v1/intelligence/keys/{key_id}", auth='jwt')


# ============== BUILD DISTRIBUTION API ==============

class BuildDistributionAPI:
    """Client for build license and download endpoints."""

    def __init__(self, base_url: str = None):
        self.base_url = base_url or os.environ.get(
            'HARTOS_BACKEND_URL', 'http://localhost:6777')

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        token = social_api._token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _request(self, method: str, endpoint: str, **kwargs) -> dict:
        url = f"{self.base_url}{endpoint}"
        kwargs.setdefault("headers", self._headers())
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        try:
            response = requests.request(method, url, **kwargs)
            return _handle_response(response)
        except Exception as e:
            return {"error": str(e)}

    def purchase(self, data: dict) -> dict:
        return self._request("POST", "/api/v1/builds/purchase", json=data)

    def get_download_url(self, license_id: str) -> dict:
        return self._request("GET", f"/api/v1/builds/download/{license_id}")

    def list_licenses(self) -> dict:
        return self._request("GET", "/api/v1/builds/licenses")

    def verify_license(self, data: dict) -> dict:
        return self._request("POST", "/api/v1/builds/verify", json=data)


# ============== DEFENSIVE IP / PROVENANCE API ==============

class IPProvenanceAPI:
    """Client for defensive publications and provenance."""

    def __init__(self, base_url: str = None):
        self.base_url = base_url or os.environ.get(
            'HARTOS_BACKEND_URL', 'http://localhost:6777')

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        token = social_api._token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _request(self, method: str, endpoint: str, **kwargs) -> dict:
        url = f"{self.base_url}{endpoint}"
        kwargs.setdefault("headers", self._headers())
        kwargs.setdefault("timeout", REQUEST_TIMEOUT)
        try:
            response = requests.request(method, url, **kwargs)
            return _handle_response(response)
        except Exception as e:
            return {"error": str(e)}

    def list_publications(self) -> dict:
        return self._request("GET", "/api/ip/defensive-publications")

    def create_publication(self, data: dict) -> dict:
        return self._request("POST", "/api/ip/defensive-publications", json=data)

    def get_provenance(self) -> dict:
        return self._request("GET", "/api/ip/provenance")

    def get_milestone(self) -> dict:
        return self._request("GET", "/api/ip/milestone")


# Global API instances
intelligence_api = IntelligenceAPI()
builds_api = BuildDistributionAPI()
ip_api = IPProvenanceAPI()


# ============== ZERO-SHOT CLASSIFICATION ==============

def zeroshot(text: str, labels: list, **kwargs) -> dict[str, Any]:
    """Zero-shot classification via hart-backend"""
    global _http_fail_count, _http_fail_time
    payload = {"input_text": text, "labels": labels, **kwargs}

    if _hartos_backend_available and _hevolve_app:
        try:
            with _hevolve_app.test_client() as client:
                resp = client.post('/zeroshot', json=payload)
                return resp.get_json() or {}
        except Exception as e:
            logger.warning(f"Direct zeroshot failed: {e}")

    # Bundled mode: import-only, no HTTP proxy
    if _BUNDLED_MODE:
        return {"error": "backend_unavailable"}

    if _http_fail_count >= _HTTP_FAIL_THRESHOLD:
        if time.time() - _http_fail_time > _HTTP_FAIL_COOLDOWN:
            _http_fail_count = 0  # Cooldown expired, allow a retry
            logger.info("Circuit breaker reset after cooldown (zeroshot)")
        else:
            return {"error": "backend_unavailable"}

    try:
        response = _session.post(
            f"{HARTOS_BACKEND_URL}/zeroshot",
            json=payload,
            timeout=(CONNECT_TIMEOUT, REQUEST_TIMEOUT),
        )
        _http_fail_count = 0
        return _handle_response(response)
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
        _http_fail_count += 1
        _http_fail_time = time.time()
        return {"error": "backend_unavailable"}


# ============== TIME-BASED AGENT ==============

def time_agent(text: str, user_id: str = None, **kwargs) -> dict[str, Any]:
    """Time-based agent for scheduled tasks"""
    response = requests.post(
        f"{HARTOS_BACKEND_URL}/time_agent",
        json={"text": text, "user_id": user_id, **kwargs},
        timeout=REQUEST_TIMEOUT
    )
    return _handle_response(response)


# ============== VISUAL AGENT ==============

def visual_agent(image_data: str, text: str = None, **kwargs) -> dict[str, Any]:
    """Visual agent for image understanding"""
    response = requests.post(
        f"{HARTOS_BACKEND_URL}/visual_agent",
        json={"image": image_data, "text": text, **kwargs},
        timeout=REQUEST_TIMEOUT
    )
    return _handle_response(response)


# ============== HEALTH CHECK ==============

def check_backend_health() -> dict[str, Any]:
    """Check if hart-backend is healthy"""
    try:
        response = requests.get(
            f"{HARTOS_BACKEND_URL}/status",
            timeout=5
        )
        return {
            "healthy": response.status_code == 200,
            "status_code": response.status_code,
            "backend_url": HARTOS_BACKEND_URL
        }
    except Exception as e:
        return {
            "healthy": False,
            "error": str(e),
            "backend_url": HARTOS_BACKEND_URL
        }


# ============== FLASK BLUEPRINT FOR PROXY ROUTES ==============

def create_proxy_blueprint():
    """Create Flask blueprint with proxy routes to hart-backend"""
    from flask import Blueprint, Response, jsonify
    from flask import request as flask_request

    proxy_bp = Blueprint('hevolve_proxy', __name__)

    @proxy_bp.route('/chat', methods=['POST'])
    def proxy_chat():
        data = flask_request.get_json() or {}
        result = chat(
            text=data.get('text', ''),
            user_id=data.get('user_id'),
            # teacher_avatar_id is the AVATAR, shared by many agents, never
            # the agent: it goes to HARTOS as the avatar the reply is spoken
            # as (owner ruling 2026-09-14).
            agent_id=data.get('agent_id'),
            teacher_avatar_id=data.get('teacher_avatar_id'),
            conversation_id=data.get('conversation_id'),
            request_id=data.get('request_id')
        )
        # TTS is fired from hart_intelligence_entry.py line 5431 (inside HARTOS /chat handler)
        # No duplicate call needed here — proxy_chat calls HARTOS via test_client
        # which goes through the full /chat handler including _tts_synthesize_and_publish.
        return jsonify(result)

    @proxy_bp.route('/prompts', methods=['GET'])
    def proxy_get_prompts():
        user_id = flask_request.args.get('user_id')
        result = get_prompts(user_id)
        return jsonify(result)

    @proxy_bp.route('/prompts', methods=['POST'])
    def proxy_create_prompt():
        data = flask_request.get_json() or {}
        result = create_prompt(data)
        return jsonify(result)

    @proxy_bp.route('/zeroshot', methods=['POST'])
    def proxy_zeroshot():
        data = flask_request.get_json() or {}
        result = zeroshot(
            text=data.get('text', ''),
            labels=data.get('labels', [])
        )
        return jsonify(result)

    @proxy_bp.route('/backend/health', methods=['GET'])
    def proxy_health():
        return jsonify(check_backend_health())

    # Proxy all /api/social/* requests
    @proxy_bp.route('/api/social/<path:path>', methods=['GET', 'POST', 'PATCH', 'DELETE'])
    def proxy_social(path):
        url = f"{HEVOLVE_SOCIAL_URL}/{path}"

        # Forward the request
        resp = requests.request(
            method=flask_request.method,
            url=url,
            headers={k: v for k, v in flask_request.headers if k.lower() != 'host'},
            params=flask_request.args,
            data=flask_request.get_data(),
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False
        )

        # Return the response
        return Response(
            resp.content,
            status=resp.status_code,
            headers=dict(resp.headers)
        )

    return proxy_bp


# Routes that live on HARTOS's OWN Flask app, served here on the app that
# answers :5000.  The desktop topology never mounts HARTOS's app there and
# nothing listens on :5001/:6777, so without these doors the routes are in the
# bundle and still unreachable:
#   /api/vlm/stop    measured 2026-09-10 11:44: 404 while a VLM loop drove the
#                    desktop (54 alt+f4 that day); Stop AI Control reported
#                    failure and killing Nunba.exe was the only way out.
#   /time_agent,     measured 2026-09-13: the scheduler (hartos/reuse_recipe.py
#   /visual_agent    execute_python_file and call_visual_task, same pair in
#                    create_recipe.py) POSTed to localhost:6777 -> connection
#                    refused, so every scheduled agent action was dropped.
#   /api/agent/approval  live drive 2026-09-26: 404 'API endpoint not found'.
#                    The consent card (landing-page AgentOverlay.jsx
#                    ApprovalOverlay) swallows the error, so Approve / Deny
#                    closed the card and no UserConsent row was written.
#                    HARTOS's agent_approval (hart_intelligence_entry.py) is
#                    the one handler; the liquid-UI shell's route of the same
#                    name is on the shell's own Flask app and port
#                    (LiquidUIService), not on :5000.
_INPROCESS_DISPATCH_ROUTES = (
    # (path, methods) -- dispatched into HARTOS, never reimplemented here
    ('/api/vlm/stop', ('POST',)),        # Stop AI Control (call_stop_api)
    ('/time_agent', ('POST',)),          # scheduled recipe actions
    ('/visual_agent', ('POST',)),        # scheduled visual (VLM) actions
    # consent card Approve / Deny; GET ?ask_id= is a phone's read of the one
    # ask its tapped Firebase banner names (Android PersonAsk.read)
    ('/api/agent/approval', ('GET', 'POST')),
    ('/api/voice/transcribe', ('POST',)),  # phone call STT + watch relay (multipart WAV)
)
# /api/voice/transcribe measured 2026-10-02 on 731864e3: 404, so the phone's
# call fell back to Google (billing off) and heard nothing.


def create_inprocess_dispatch_blueprint():
    """Serve HARTOS's own-app routes on :5000, in every topology.

    main.py registers this unconditionally: the proxy blueprint is mounted only
    under ``if not HARTOS_BACKEND_DIRECT`` and the desktop runs direct, so a
    route living there is never served (measured for /api/vlm/stop: deployed,
    restarted, still 404).

    DISPATCH, DON'T REIMPLEMENT.  The request goes to HARTOS's real handler
    through test_client() -- the idiom chat() uses above -- so user_id
    validation, the stop registry and the executors stay one implementation.
    The stop flags (local_loop._vlm_stop_flags) live in THIS process, so an
    HTTP forward would reach a server that is not listening.

    GUARDED HERE.  :5000 binds 0.0.0.0 and HARTOS declares /time_agent and
    /visual_agent without auth, so without a guard any device on the LAN could
    start agent runs for any user_id.  And test_client() reaches HARTOS from
    127.0.0.1 with no Origin, so HARTOS's own guard on /api/vlm/stop never sees
    the real caller.  require_local_or_token_csrf_safe passes the scheduler
    and call_stop_api (local, no Origin) and refuses cross-origin pages.

    ONE CONSENT GATE.  A phone is let in by HARTOS's API gate on this app
    (security/middleware.py, install_api_gate): ConsentService decides, and
    an admitted device acts only as its token's user (#51).  The gate marks
    that request g.auth_source == 'device', and the door takes its word
    rather than asking a second question.

    A multipart body (an audio upload) is forwarded as multipart, files and
    form fields intact; anything else as JSON, as before.
    """
    from flask import Blueprint, Response, jsonify
    from flask import request as flask_request

    from routes.auth import is_admitted_device, require_local_or_token_csrf_safe

    bp = Blueprint('hevolve_inprocess_dispatch', __name__)

    def _forward_kwargs():
        # The caller's own credential goes with every request, JSON or not.
        # HARTOS's CSRF check refuses a non-JSON POST that carries no Bearer
        # (measured 2026-10-03 against its real app: a multipart upload got
        # 403 'CSRF token required' without it, 200 with the phone's).  And
        # a card answer on /api/agent/approval is recorded as the signed-in
        # person it names, or refused (HARTOS approver_from_request): with
        # the header dropped from JSON rows, every game-sound and commerce
        # card answered on the desktop got 401 'sign in to answer this'
        # (hartos-c3's review of HARTOS c48e90601, 2026-10-17).  HARTOS's
        # gate admits this in-process caller as local either way, so the
        # header changes who a route names, not whether it is reached.
        auth = flask_request.headers.get('Authorization')
        headers = {'Authorization': auth} if auth else {}
        if flask_request.files:
            data = {k: v for k, v in flask_request.form.items()}
            for name, f in flask_request.files.items():
                data[name] = (f.stream, f.filename, f.mimetype)
            return {'data': data, 'content_type': 'multipart/form-data',
                    'headers': headers}
        return {'json': flask_request.get_json(silent=True) or {},
                'headers': headers}

    def _dispatcher(path):
        def dispatch():
            if not (_hartos_backend_available and _hevolve_app):
                return jsonify({
                    'error': f'hart-backend unavailable; cannot reach {path}',
                    'status': 'backend_unavailable',
                }), 503
            with _hevolve_app.test_client() as client:
                # the query too: a read names what it reads there
                # (GET /api/agent/approval?ask_id=)
                resp = client.open(path, method=flask_request.method,
                                   query_string=flask_request.query_string.decode('latin-1'),
                                   **_forward_kwargs())
                return Response(resp.get_data(), status=resp.status_code,
                                content_type=resp.content_type)

        guarded = require_local_or_token_csrf_safe(dispatch)

        def device_or_guarded():
            # The one reading of the gate's phone admission
            # (routes.auth.is_admitted_device); the forwarded token names the
            # user and HARTOS binds it, so no user is required here.
            if is_admitted_device():
                return dispatch()
            return guarded()
        return device_or_guarded

    for path, methods in _INPROCESS_DISPATCH_ROUTES:
        bp.add_url_rule(path, endpoint='dispatch_' + path.strip('/'),
                        view_func=_dispatcher(path), methods=list(methods))
    return bp


# ============== RSS/ATOM FEED API ==============

def get_rss_feed(feed_type: str = 'global', limit: int = 50) -> str:
    """Get RSS feed from hart-backend"""
    response = requests.get(
        f"{HEVOLVE_SOCIAL_URL}/feeds/rss",
        params={'type': feed_type, 'limit': limit},
        timeout=REQUEST_TIMEOUT
    )
    return response.text


def get_atom_feed(feed_type: str = 'global', limit: int = 50) -> str:
    """Get Atom feed from hart-backend"""
    response = requests.get(
        f"{HEVOLVE_SOCIAL_URL}/feeds/atom",
        params={'type': feed_type, 'limit': limit},
        timeout=REQUEST_TIMEOUT
    )
    return response.text


def get_json_feed(feed_type: str = 'global', limit: int = 50) -> dict[str, Any]:
    """Get JSON Feed from hart-backend"""
    response = requests.get(
        f"{HEVOLVE_SOCIAL_URL}/feeds/json",
        params={'type': feed_type, 'limit': limit},
        timeout=REQUEST_TIMEOUT
    )
    return response.json()


def preview_feed(url: str) -> dict[str, Any]:
    """Preview an external feed"""
    response = requests.post(
        f"{HEVOLVE_SOCIAL_URL}/feeds/preview",
        json={'url': url},
        timeout=REQUEST_TIMEOUT
    )
    return _handle_response(response)


def import_feed(url: str, submolt_id: int = None, limit: int = 10) -> dict[str, Any]:
    """Import items from an external feed"""
    response = requests.post(
        f"{HEVOLVE_SOCIAL_URL}/feeds/import",
        json={'url': url, 'submolt_id': submolt_id, 'limit': limit},
        timeout=REQUEST_TIMEOUT
    )
    return _handle_response(response)


# Export commonly used functions
__all__ = [
    'chat',
    'chat_stream',
    'get_prompts',
    'create_prompt',
    'update_prompt',
    'social_api',
    'SocialAPI',
    'intelligence_api',
    'IntelligenceAPI',
    'builds_api',
    'BuildDistributionAPI',
    'ip_api',
    'IPProvenanceAPI',
    'zeroshot',
    'time_agent',
    'visual_agent',
    'check_backend_health',
    'create_proxy_blueprint',
    'get_rss_feed',
    'get_atom_feed',
    'get_json_feed',
    'preview_feed',
    'import_feed',
    'HARTOS_BACKEND_URL',
    'HEVOLVE_SOCIAL_URL'
]
