"""
llama_config.py - Configuration and management for Llama.cpp server

Provides configuration management, server lifecycle, and API interface
for the Llama.cpp local AI server.

Historical note:
  _compute_budget and select_best_model_for_hardware were DELETED from
  LlamaConfig. Model selection is now the orchestrator's job
  (models.orchestrator.get_orchestrator().select_best).  Both the
  method deletion AND this comment are enforced by
  tests/test_llama_config.py::TestComputeBudgetMethodsDeleted — if you
  re-introduce either symbol here, that test will fail.
"""
import json
import logging
import ntpath
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

from llama.llama_installer import (
    BYTES_PER_GIB,
    MODEL_PRESETS,
    QWEN4_RUNTIME_FAMILY,
    QWEN35_RUNTIME_FAMILY,
    LlamaInstaller,
    ModelPreset,
    home_dir,
    model_size_gib,
)

logger = logging.getLogger('NunbaLlamaConfig')

# The one publisher of the llama geometry env pair (HEVOLVE_LLAMA_CTX_SIZE /
# HEVOLVE_LLAMA_SLOTS).  See core/llama_geometry.py.
#
# Guarded because standalone Nunba dev checkouts run without HARTOS on the
# path.  Skipping the publish there is correct rather than merely tolerable:
# the ONLY consumer of those variables is HARTOS's wire trimmer
# (core.llm_outbound_logger._get_budget_per_slot), so with HARTOS absent the
# publish has no reader.  Deliberately NOT given a fallback that re-spells the
# variable names — two spellings of one name is the defect this removes.
try:
    from core.llama_geometry import publish_geometry
except ImportError:
    publish_geometry = None


#: The sampler flags each declared runtime family runs with, from its model
#: card.  A preset declaring one of these families also gets the VRAM-aware
#: context sizing (_derive_ctx_size); one declaring none is a generic llama.cpp
#: model and gets neither.
RUNTIME_FAMILY_SAMPLING = {
    QWEN35_RUNTIME_FAMILY: ["--temp", "0.7", "--top-k", "20", "--top-p", "0.95",
                            "--no-context-shift"],
    # The Qwen4 card's NON-thinking sampling: every Nunba server runs with
    # thinking off (enable_thinking false, --reasoning-budget 0), so the
    # thinking-mode set would sample the wrong template.  The card asks no
    # --no-context-shift.
    QWEN4_RUNTIME_FAMILY: ["--temp", "0.7", "--top-p", "0.8", "--top-k", "20",
                           "--min-p", "0.0", "--presence-penalty", "1.5"],
}


def _runtime_family(model_preset):
    """The runtime family a preset declares, when it is one this file
    configures (RUNTIME_FAMILY_SAMPLING), else None: the one family predicate
    for the context sizing and the sampler flags.

    Qwen3.6 and Tiel-Coder use the same llama.cpp architecture family as the
    shipped Qwen3.5 presets, and Qwen4 has its own, so keeping this as a
    declared-family predicate prevents new catalog rows from silently losing
    their context and sampler configuration.
    """
    family = getattr(model_preset, 'runtime_family', None)
    return family if family in RUNTIME_FAMILY_SAMPLING else None


def fresh_free_vram_gb(vm) -> float:
    """Free VRAM NOW, in GB -- a new sample, not the memoized one.

    get_free_vram() reads detect_gpu()'s memo, so two reads around a spawn
    returned the same number and the residency delta was always 0.0 (#110):
    no model's cost was ever recorded. Forcing the refresh is the answer
    _get_ctx_size already uses, for the same reason (117-second-stale
    sample, measured 2026-09-10). get_free_vram() then keeps its
    CUDA/Metal rule for what "free" means.
    """
    vm.refresh_gpu_info(force=True)
    return float(vm.get_free_vram())


def main_llm_room_gb(vm, serving: bool) -> float:
    """The VRAM the main LLM can count on, in GB: what is free plus, while
    the main LLM is ``serving``, what it already holds (the ledger's 'llm'
    row).

    Only while it serves: the row is dropped only by stop_server, so a
    server that crashed, or one another process started and this one never
    stops, leaves it behind.  nvidia-smi already counts that freed memory as
    free, and crediting the row again counts it twice (review of 5fb12e87,
    F1: 0.6 free + 2.7 freed + 2.7 stale = 6.0 GB "room" on an 8 GB card
    with the face and speech up, and a 5.5 GB model would be started into
    an out-of-memory).

    get_free_vram() counts the serving main LLM's memory as used, so a model
    that is already loaded never fits "free" alone.  Owner 2026-12-01: "4b is
    too big for available compute despite the fact model is already loaded":
    the 4B served while the face, speech and caption models left ~0.6 GB
    free, and the setup card said it would pick a smaller model.  The one
    reader for every fit of the main LLM (diagnose's budget and its
    occupied-GPU test, auto-setup's coexistence check); no other model's row
    is added back."""
    held = ((vm.get_allocations() or {}).get('llm') or 0.0) if serving else 0.0
    return float(vm.get_free_vram()) + float(held)


def spawn_vram_delta_gb(before, after):
    """What a spawn cost on the card, or None when the delta can't be trusted.

    Another process can allocate or release during the spawn window, so a
    negative, tiny (< 0.05) or absurd (>= 512) delta is dropped rather than
    booked or recorded; the next spawn measures again.
    """
    if before is None or after is None:
        return None
    delta = before - after
    if 0.05 < delta < 512:
        return round(delta, 3)
    return None


# The weight file the ledger's 'llm' row was MEASURED for in this process,
# and the figure booked.  The row itself is only a number, so a reuse of a
# running server could not tell a measured booking from a file-size one and
# wrote the file size over it (11-17: this process spawned the 2B at 10:54
# and measured 2.910 GiB; the 11:41 switch reused that server, and Nunba
# 1d352a71 would have booked 1.248, the 2B's file size).  Kept in memory
# because the ledger it describes is in memory too.
_llm_measured = {'file': None, 'gb': None}


def book_llm_vram(vm, gb, measured_file=None):
    """Write the VRAM ledger's 'llm' row.

    ``measured_file`` is the weight file when ``gb`` was measured on the card
    around its spawn; leave it None when ``gb`` is the file size.
    """
    vm._allocations['llm'] = gb
    _llm_measured['file'] = (ntpath.basename(str(measured_file))
                             if measured_file else None)
    _llm_measured['gb'] = gb if measured_file else None


def llm_vram_measured_for(vm, file_name) -> bool:
    """True when the 'llm' row still holds the figure this process measured
    for the weight file ``file_name``.  No row, a row measured for another
    file, or a row another writer changed since all read False."""
    return (_llm_measured['file'] == ntpath.basename(str(file_name))
            and _llm_measured['gb'] == vm._allocations.get('llm'))


# ── The chat model's run modes (HARTOS vram_manager.MODE_LADDER['llm_main']) ──
# 'gpu' (everything on the GPU), 'cpu_projector' (weights and KV cache on the GPU, the vision
# projector in RAM) and 'cpu_only'.  A mover says the mode (LlamaConfig.set_run_mode: HARTOS
# model_lifecycle._restart_llm, models/orchestrator.LlamaLoader.load); the spawn reads it only
# through _chat_run_mode and _mode_flags.  projector_offload.md D1-D3.
CHAT_RUN_MODES = ('gpu', 'cpu_projector', 'cpu_only')
#: The run modes that keep the weights on the GPU.
CHAT_MODES_ON_GPU = ('gpu', 'cpu_projector')
#: Owner 12-01: "1024px in CPU".  The largest image side the projector encodes while it runs in
#: RAM ('cpu_projector'); its token cap is this at the projector's own patch size
#: (projector_image_tokens).
CPU_PROJECTOR_IMAGE_PX = 1024

# "alloc_compute_meta:      CUDA0 compute buffer size =   223.30 MiB": the projector's compute
# buffer on one backend, as llama-server logs it when it warms the projector up.
_PROJECTOR_BUFFER_LINE = re.compile(
    r'alloc_compute_meta:\s+(\S+)\s+compute buffer size\s*=\s*([0-9.]+)\s*MiB')


def projector_image_tokens(mmproj_path):
    """The image-token cap for a projector on the CPU: CPU_PROJECTOR_IMAGE_PX at the projector's
    own image grid (its GGUF header's patch size times its spatial merge, read by HARTOS
    model_catalog.read_gguf_facts): 1024 px at 16 x 2 is 32 x 32 = 1024 tokens.  None when the
    header does not say, and then no cap is passed (the model's own default stands)."""
    try:
        from integrations.service_tools.model_catalog import read_gguf_facts
        px = read_gguf_facts(str(mmproj_path)).get('image_token_px')
    except Exception:
        logger.debug("projector image grid not read", exc_info=True)
        return None
    if not px:
        return None
    return max(1, CPU_PROJECTOR_IMAGE_PX // int(px)) ** 2


def projector_share_gb(mmproj_path, log_text):
    """The projector's share of the chat model's GPU need, from this machine's own numbers
    (projector_offload.md D1, never a constant 864 MiB): the projector file's size on disk plus
    the last GPU compute buffer its server logged in ``log_text`` (one start's section of the
    server log).  A start that logged no buffer (build 12858 does not log it at its default
    verbosity) gives the file alone.  None when the file cannot be read."""
    try:
        size = os.path.getsize(str(mmproj_path))
    except OSError:
        return None
    gpu_mib = [float(m.group(2)) for m in _PROJECTOR_BUFFER_LINE.finditer(log_text or '')
               if not m.group(1).upper().startswith('CPU')]
    return size / 1024 ** 3 + (gpu_mib[-1] / 1024 if gpu_mib else 0.0)


def embeddings_args(spec_args) -> list:
    """``--embeddings`` for the main server, unless the spawn runs MTP.

    The one writer of that flag.  Measured 2026-09-24 (Tiel-Coder 35B-A3B
    MTP, llama.cpp b9180+): with ``--embeddings`` beside ``--spec-type
    draft-mtp`` llama-server dies at load with GGML_ASSERT "missing
    result_norm/result_embd tensor"; the identical command without it loads
    and serves.  The watchdog respawns from config, so the MTP preset left the
    desktop with no LLM at all.  MTP is what the preset exists for, and
    hevolveai already treats a server without the route as "no native
    embedding" (_probe_native_embedding -> None), so the route steps aside.
    """
    args = list(spec_args or [])
    if 'draft-mtp' in args:
        logger.warning(
            "MTP spawn: leaving out --embeddings (llama.cpp asserts with both); "
            "hevolveai's native /embedding route is off while this model serves")
        return []
    return ['--embeddings']


# Task #652 — thinking MUST be off for every local llama-server.
#
# ``--reasoning-budget 0`` below already DECLARES that intent, but on
# llama.cpp build 10330 (687e77892) it no longer ACHIEVES it: that flag is
# implemented by injecting an end-of-thinking tag (hence its sibling
# ``--reasoning-budget-message``), not by setting ``enable_thinking=false``
# in the chat template.  Meanwhile ``--reasoning-format deepseek`` keeps
# working and moves the thoughts into ``message.reasoning_content``.  The
# combination is the worst case: the model thinks anyway AND the thinking is
# routed OUT of ``message.content``, so ``content`` comes back EMPTY.
#
# Measured 2026-08-12 on :8080/GPU by replaying real recorded bodies: 8/8
# draft-classifier calls returned content_len=0 with reasoning_len 1817-2223,
# and the live app logged reply_len=0 / confidence=0.0 / every classifier flag
# null on 45/45 turns.  With this env var set: content_len 538-2338,
# reasoning_len 0, and the app's own draft-telemetry went to reply_len=52,
# confidence=0.95, delegate='none', is_casual=true.
#
# WHY AN ENV VAR AND NOT A CLI FLAG (load-bearing, do not "simplify"):
# llama-server flags are coupled to the binary version and are NOT backward
# compatible — an UNKNOWN CLI FLAG MAKES llama-server EXIT, which would turn
# a thinking bug into a total LLM outage on any box with a different
# llama.cpp build.  An unknown ENV VAR is simply ignored.  ``--help`` on this
# build documents the pairing itself:
#   --chat-template-kwargs STRING  ... (env: LLAMA_ARG_CHAT_TEMPLATE_KWARGS)
# so this is the same parameter, reached by the version-safe spelling.
# Precedent in this file: HEVOLVE_LLAMA_MTP_N exists because the guessed flag
# ``--mtp-n`` did not exist in the local binary.
#
# ONE authority for both spawn sites (main server + caption/draft server) so
# the two can never drift on whether thinking is suppressed.
_LLAMA_THINK_OFF_ENV = 'LLAMA_ARG_CHAT_TEMPLATE_KWARGS'
_LLAMA_THINK_OFF_VALUE = '{"enable_thinking":false}'

# The prompt cache each llama-server keeps in host RAM.  Build 10330's own
# ``--help``: ``--cache-ram N  set the maximum cache size in MiB (default:
# 8192, -1 - no limit, 0 - disable) (env: LLAMA_ARG_CACHE_RAM)``.  Neither
# spawn set it, so each server could keep 8 GB of prompts.  Measured on the
# owner's desktop 2026-11-05 23:05Z (39.7 GB RAM, 0.14 GB free): the 4B
# server held 15.2 GB private and its log evicted 100-531 MiB entries at the
# cap; the caption server held 5.7 GB and grew 86 MB a minute.  Measured with
# 2048 set (2026-11-06/07, same desktop): both servers level off at their
# start size + ~2.1 GB, and the 4B still took 8.3% of its prompt tokens from
# the cache (2129 tasks) against 8.0% uncapped (740 tasks), so the cap cost
# no measurable reuse.  Same env-var spelling as thinking-off, for the same
# reason: an older build ignores it instead of exiting.  An operator's own
# setting wins (-1 restores no limit).
_LLAMA_CACHE_RAM_ENV = 'LLAMA_ARG_CACHE_RAM'
_LLAMA_CACHE_RAM_MIB = '2048'


def _darwin_unified_free_gib() -> float:
    """Available unified memory in GiB on macOS; 0.0 if unreadable.

    Used only by the ctx-size decision (see _derive_ctx_size).  0.0 keeps
    the caller's existing smallest-tier behaviour when psutil is missing.

    TODO(remove): a stopgap until hertz-ai/HARTOS#178
    (vram_manager._probe_gpu fills the Metal reading on a Mac
    with no vendor tools) is merged and in the HARTOS Nunba ships.  Then the
    probe's free_gb is non-zero on a Mac, this branch never runs, and it and
    this helper are deleted.
    """
    try:
        import psutil
        return psutil.virtual_memory().available / (1024 ** 3)
    except Exception:
        return 0.0


def llama_child_env(base: dict | None = None) -> dict:
    """Environment for a spawned llama-server: inherited env + thinking off
    + a bounded host-RAM prompt cache.

    Pure dict construction — no I/O, no mutation of ``os.environ`` (which
    would leak the setting to every unrelated child of this process).
    An operator who has deliberately set either variable wins; we never
    override an explicit choice.
    """
    env = dict(base) if base is not None else os.environ.copy()
    env.setdefault(_LLAMA_THINK_OFF_ENV, _LLAMA_THINK_OFF_VALUE)
    env.setdefault(_LLAMA_CACHE_RAM_ENV, _LLAMA_CACHE_RAM_MIB)
    return env


# PERF-2 (audit #564): Nunba's raw log writers append unbounded — the
# llama-server stdout/stderr log reached ~68MB.  ONE canonical rotation point
# for Nunba raw log writers (no parallel rotation impl): rename → .old past the
# cap, one backup generation.  We KEEP the llama log verbose — its slot /
# "context size exceeded" lines are load-bearing diagnostics — and only BOUND
# it.  Cap via HEVOLVE_RAW_LOG_MAX_MB (default 20).
def _rotate_log_if_oversized(path: str, max_bytes: int | None = None) -> bool:
    """Rename ``path`` → ``path + '.old'`` when it exceeds ``max_bytes``.

    Best-effort, never raises; one backup generation (prior .old overwritten).
    Returns True iff a rotation happened.  Sole rotation impl for Nunba's raw
    log writers — callers must not re-implement it (DRY / no parallel path)."""
    if max_bytes is None:
        try:
            max_bytes = max(1, int(os.environ.get('HEVOLVE_RAW_LOG_MAX_MB', '') or 20)) * 1024 * 1024
        except ValueError:
            max_bytes = 20 * 1024 * 1024
    try:
        if os.path.getsize(path) <= max_bytes:
            return False
    except OSError:
        return False  # missing / unstatable → nothing to rotate
    try:
        os.replace(path, path + '.old')
        return True
    except OSError:
        return False


def publish_setup_progress(event: dict) -> None:
    """Show ``event`` on the chat's setup card (the frontend's
    SetupProgressCard: one card per ``job_type``, ``status`` 'error' a
    failure, ``complete`` the end of a run), through HARTOS's
    integrations.social.realtime.publish_event.  Best effort: a card that
    cannot be shown is logged and never stops the work it reports.  The one
    publisher of that card in this file: the AMD build (_do_start_server)
    and the caption model's download (_fetch_missing_caption_files) each
    used to carry their own copy of this try/import/publish."""
    try:
        from integrations.social.realtime import publish_event
        publish_event('setup_progress', {'type': 'setup_progress', **event})
    except Exception as e:
        logger.debug(f"setup card for {event.get('job_type')} not shown: {e}")


def model_files_room(installer, preset):
    """The room check before a model's files are downloaded into the
    installer's folder: the one rule for the caption model's download, the
    chosen chat model's, Auto Setup's and the model page's (#323 C; F1 of
    hartos-84's review of HARTOS ec0f27a7e).

    Returns (missing, need, verdict, why):
      ``missing``  the preset's files that are not on disk: its weights, its
                   projector, or both;
      ``need``     their sizes summed from HARTOS's one table
                   (model_catalog.model_weight_bytes), 0 when one has none;
      ``verdict``  'fits', 'no_room' (the free disk where the installer
                   downloads to, core.platform_paths.free_bytes, is less than
                   the need), or 'unknown' (a size or the free disk could not
                   be read);
      ``why``      for 'no_room' and 'unknown', the words after "<what> was
                   not downloaded: ".
    Nothing missing: ([], 0, 'fits', '').  A download nobody clicked for
    (required setup, done without asking: the caption model's and the chosen
    chat model's missing files) goes on only on 'fits'; a person's own click
    stops only on 'no_room'."""
    wants_mmproj = bool(preset.has_vision and preset.mmproj_file)
    missing = []
    if not installer.get_model_path(preset):
        missing.append(preset.file_name)
    if wants_mmproj and not installer.get_mmproj_path(preset):
        missing.append(preset.mmproj_file)
    if getattr(preset, 'engram_file', None) and not installer.get_engram_path(preset):
        missing.append(preset.engram_file)
    if not missing:
        return missing, 0, 'fits', ''
    try:
        from integrations.service_tools.model_catalog import model_weight_bytes
        sizes = [model_weight_bytes(name) for name in missing]
    except Exception as e:
        logger.warning(f"the catalog sizes of {missing} could not be read: {e}")
        sizes = [None]
    need = sum(sizes) if all(sizes) else 0
    where = installer.models_dir
    try:
        from core.platform_paths import free_bytes
        free = free_bytes(where)
    except Exception as e:
        return missing, need, 'unknown', (f"the free disk in {where} could not be "
                                          f"read ({e}).")
    if not need:
        return missing, need, 'unknown', ("its size is not in the model catalog, so "
                                          "whether it fits cannot be told.")
    if free < need:
        both = ' (the model and its image projector)' if len(missing) > 1 else ''
        return missing, need, 'no_room', (
            f"it needs about {need / 1e9:.1f} GB free in {where}{both} and there is "
            f"{free / 1e9:.1f} GB. Free some space there; it is tried again the next "
            f"time it is needed.")
    return missing, need, 'fits', ''


#: The chosen main models whose download runs now in this process
#: (LlamaConfig._fetch_chosen_model): one at a time per weight file, so two
#: starts never fetch one file into the same place at once.
_CHOSEN_FETCHES = set()
_CHOSEN_FETCHES_LOCK = threading.Lock()


class ServerType:
    """Enum for server type detection"""
    NOT_RUNNING = "not_running"
    NUNBA_MANAGED = "nunba_managed"
    EXTERNAL_LLAMA = "external_llama"
    OTHER_SERVICE = "other_service"


def _probe_never_connected(exc: BaseException) -> bool:
    """True when a ``requests`` probe failed before a connection existed:
    nothing listens on the port, so NOT_RUNNING is simply the answer.

    ``requests.exceptions.ConnectionError`` alone does not say that.  It is
    also what a server that accepted and then dropped, reset or garbled its
    reply raises (``ProtocolError('Connection aborted.', ...)``).  What marks
    a connection that never formed is the urllib3 reason beneath it
    (``NewConnectionError``, a ``ConnectTimeoutError`` in urllib3 2.x) or a
    ``ConnectTimeout``, which is how a free port answers on Windows.
    """
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    from urllib3.exceptions import ConnectTimeoutError, NewConnectionError
    cause = exc.args[0] if getattr(exc, 'args', None) else None
    reason = getattr(cause, 'reason', cause)
    return isinstance(reason, (NewConnectionError, ConnectTimeoutError))


# Common LLM endpoints to scan
KNOWN_LLM_ENDPOINTS = [
    {"name": "Ollama", "base_url": "http://localhost:11434",
     "health": "/api/tags", "completions": "/api/generate", "type": "ollama"},
    {"name": "LM Studio", "base_url": "http://localhost:1234",
     "health": "/v1/models", "completions": "/v1/completions", "type": "openai"},
    {"name": "LocalAI", "base_url": "http://localhost:8080",
     "health": "/v1/models", "completions": "/v1/completions", "type": "openai"},
    # Port 5000 excluded — Nunba's own Flask runs there
    {"name": "Text Generation WebUI", "base_url": "http://localhost:7860",
     "health": "/v1/models", "completions": "/v1/completions", "type": "openai"},
    {"name": "vLLM", "base_url": "http://localhost:8000",
     "health": "/v1/models", "completions": "/v1/completions", "type": "openai"},
    {"name": "KoboldCpp", "base_url": "http://localhost:5001",
     "health": "/api/v1/model", "completions": "/api/v1/generate", "type": "kobold"},
    {"name": "Jan", "base_url": "http://localhost:1337",
     "health": "/v1/models", "completions": "/v1/chat/completions", "type": "openai"},
]


def _scan_via_canonical_resolver() -> dict | None:
    """First-priority scan: ask HARTOS's canonical LLM URL resolver.

    ``core.port_registry.get_local_llm_url()`` walks 7 candidate
    sources (env vars, ``~/.nunba/llama_config.json:server_port``,
    ``external_llm_endpoint.base_url``, port-registry default, …) and
    probes each.  If a Nunba-managed llama-server is running on a
    non-default port (e.g. 8082), the legacy KNOWN_LLM_ENDPOINTS list
    misses it but this resolver finds it.  Routing through
    ``core.health_probe.probe_llm`` keeps a SINGLE source of truth —
    no parallel "is the LLM up?" implementations (Gate 4 / DRY).

    Returns the legacy shape that ``scan_existing_llm_endpoints``
    callers expect, or None when the resolver can't reach anything.
    """
    try:
        from core.health_probe import probe_llm
    except ImportError:
        return None
    info = probe_llm()
    if info.get('status') != 'up':
        return None
    url = info.get('url') or ''
    if not url:
        return None
    base = url.rstrip('/').rstrip('/v1').rstrip('/')
    models = info.get('models') or []
    name = models[0] if models else 'llama.cpp (canonical resolver)'
    logger.info(
        f"Canonical LLM resolver found running server at {base} "
        f"(model={name}) — reusing instead of starting a new one")
    return {
        "name": name,
        "base_url": base,
        "completions": base + "/v1/chat/completions",
        "type": "openai",
    }


def _openai_models_or_none(response) -> list | None:
    """Return the model list from a genuine OpenAI ``/v1/models`` 200
    response, else ``None``.

    A real llama.cpp / LM Studio / vLLM server answers HTTP 200 with a
    JSON body ``{"data": [ ...models... ]}`` (a non-empty list).  An
    HTML/SPA catch-all — the app's OWN Flask (5000/6777) or a dead
    :8080 — ALSO returns 200 for ``/v1/models``, so status alone is not
    enough.  Single validator shared by both ``scan_existing_llm_endpoints``
    and ``scan_openai_compatible_ports`` (Gate 4 / DRY: one gate, no
    parallel "is this a real LLM 200?" implementations).
    """
    if response.status_code != 200:
        return None
    try:
        payload = response.json()
    except Exception:
        return None
    models = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(models, list) or not models:
        return None
    return models


def scan_existing_llm_endpoints() -> dict | None:
    """
    Scan for existing LLM endpoints on the system.
    Returns the first working endpoint found, or None if none found.

    Lookup order:
      1. ``core.health_probe.probe_llm`` — canonical Nunba/HARTOS
         resolver (covers env, llama_config.json, port_registry).
      2. Legacy KNOWN_LLM_ENDPOINTS list — third-party LLMs (Ollama,
         LM Studio, vLLM, …) that the canonical resolver doesn't know
         about.

    Returns:
        Dict with endpoint info if found: {"name", "base_url", "completions", "type"}
        None if no endpoints found
    """
    logger.info("Scanning for existing LLM endpoints...")

    # 1. Canonical resolver first — finds Nunba's own llama-server on
    # whatever port it actually bound to (8082 etc.), not just :8080.
    canonical = _scan_via_canonical_resolver()
    if canonical:
        return canonical

    # 2. Legacy third-party LLM scan — Ollama, LM Studio, vLLM, etc.
    for endpoint in KNOWN_LLM_ENDPOINTS:
        try:
            # Try the health endpoint
            health_url = endpoint["base_url"] + endpoint["health"]
            logger.debug(f"Checking {endpoint['name']} at {health_url}")

            response = requests.get(health_url, timeout=2)
            # OpenAI-type entries probe /v1/models, which an HTML/SPA catch-all
            # (the app's own Flask, or a dead :8080) also answers 200 — require a
            # real JSON model list, the SAME gate as scan_openai_compatible_ports.
            if endpoint["type"] == "openai":
                valid = _openai_models_or_none(response) is not None
            else:
                valid = response.status_code == 200
            if valid:
                logger.info(f"Found existing LLM endpoint: {endpoint['name']} at {endpoint['base_url']}")
                return {
                    "name": endpoint["name"],
                    "base_url": endpoint["base_url"],
                    "completions": endpoint["base_url"] + endpoint["completions"],
                    "type": endpoint["type"]
                }
        except requests.exceptions.RequestException:
            # Endpoint not available, continue scanning
            pass
        except Exception as e:
            logger.debug(f"Error checking {endpoint['name']}: {e}")

    logger.info("No existing LLM endpoints found")
    return None


def scan_openai_compatible_ports(ports: list[int] = None) -> dict | None:
    """
    Scan additional ports for OpenAI-compatible endpoints.

    Args:
        ports: List of ports to scan (defaults to common ports)

    Returns:
        Dict with endpoint info if found, None otherwise
    """
    if ports is None:
        # Genuinely-EXTERNAL LLM servers only (Ollama 11434, LM Studio 1234,
        # etc.).  EXCLUDE the app's OWN ports — the Flask backend (5000 desktop /
        # 6777 OS) and the app-managed local llama-server (8080/8081/8082) — so
        # the scan never adopts THIS app as its own "external LLM".  That
        # false-adoption set use_external_llm=True pointing at a dead :8080 and
        # SUPPRESSED the local llama.cpp install (the Flask SPA catch-all returns
        # 200 for /v1/models, which fooled the old status-only check).
        ports = [11434, 1234, 1337, 8000, 3000, 3001, 4000]

    for port in ports:
        try:
            url = f"http://localhost:{port}/v1/models"
            response = requests.get(url, timeout=1)
            # Require a REAL OpenAI /v1/models JSON (a non-empty list of models),
            # not just any 200 — an HTML/SPA page also returns 200 and must NOT be
            # mistaken for an LLM server.  Shared gate: _openai_models_or_none.
            models = _openai_models_or_none(response)
            if not models:
                continue
            logger.info(f"Found OpenAI-compatible LLM endpoint on port {port} "
                        f"({len(models)} model(s))")
            return {
                "name": f"OpenAI-compatible (port {port})",
                "base_url": f"http://localhost:{port}",
                "completions": f"http://localhost:{port}/v1/completions",
                "type": "openai"
            }
        except Exception:
            pass

    return None


#: Process-local cache of the resolved inference preference, read via
#: LlamaConfig.cached_intelligence_preference() and invalidated by
#: set_intelligence_preference (the only writer). Exists so /chat does not pay a
#: mkdir + LlamaInstaller + JSON read on every single turn. ONE cache: callers
#: must not keep their own, or the field stops having a single answer again.
_PREF_CACHE = None

#: How long a model load is waited for: a llama-server answering 503
#: "Loading model" past this is treated as failed.  ONE value for every wait
#: on a load (the post-spawn VRAM measurement and auto-setup's wait for a
#: server already loading on the main port), so they cannot drift apart.
MODEL_LOAD_WAIT_S = 90

#: The file in the config dir that a server start holds while it is under
#: way: _start_server_once writes it, _wait_for_start_under_way waits it out.
_SERVER_START_LOCK = '.server_starting.lock'


class LlamaConfig:
    """Manages Llama.cpp configuration and server lifecycle"""

    def __init__(self, config_dir: str | None = None):
        """
        Initialize configuration

        Args:
            config_dir: Directory for config files (defaults to ~/.nunba)
        """
        home = home_dir()
        self.config_dir = Path(config_dir) if config_dir else home / ".nunba"
        self.config_file = self.config_dir / "llama_config.json"
        self.server_status_file = self.config_dir / "server_status.json"
        self.config_dir.mkdir(parents=True, exist_ok=True)

        self.server_process: subprocess.Popen | None = None
        self._server_starting = False  # Lock to prevent double start

        # Load or create config
        self.config = self._load_config()
        self.installer = LlamaInstaller(config_dir=self.config_dir)

        # Update API base with configured port
        self.api_base = f"http://127.0.0.1:{self.config.get('server_port', 8080)}/v1"

    def _load_config(self) -> dict:
        """Load configuration from file or create default"""
        if self.config_file.exists():
            try:
                with open(self.config_file) as f:
                    cfg = json.load(f)
                # Migrate: bump context_size if still at old default (4096)
                # Agent creation (autogen multi-turn) needs at least 8192
                if cfg.get('context_size', 0) < 8192:
                    cfg['context_size'] = 8192
                    try:
                        with open(self.config_file, 'w') as f:
                            json.dump(cfg, f, indent=2)
                        logger.info("Migrated context_size to 8192")
                    except Exception:
                        pass
                return cfg
            except Exception as e:
                logger.error(f"Failed to load config: {e}")

        # Default configuration
        # Only enable GPU if hardware supports it AND binary will support it
        # Start with conservative default (False), will be updated after installation
        return {
            "first_run": True,
            "auto_start_server": True,
            "selected_model_index": 0,  # Default to recommended model
            "server_port": 8080,
            "use_gpu": False,  # Will be set to True after successful GPU-enabled installation
            "context_size": 8192,
            # Cloud provider fields (non-secret — keys stored in encrypted vault)
            "cloud_provider": None,   # e.g. "openai", "anthropic", "groq"
            "cloud_model": None,      # e.g. "gpt-4o-mini", "claude-sonnet-4-20250514"
            "llm_mode": "local",      # "local" | "cloud" | "hybrid"
            "llama_cpp_build": None,  # Cached llama.cpp build number
        }

    def _save_config(self):
        """Save configuration to file ATOMICALLY.

        A plain ``open(..., 'w')`` truncates before it writes, so a crash or a
        second writer mid-write leaves a HALF-WRITTEN llama_config.json — the
        node's core config, which then fails to parse at boot. That window
        widened once /chat began persisting the user's inference preference on a
        concurrent request path. Write a sibling temp file and ``os.replace``,
        which is atomic on Windows and POSIX, so a reader sees either the old
        file or the new one and never a truncated one.

        'run_mode' is never written (set_run_mode): it says how one start runs,
        so a later launch starts as the machine allows, never in a mode chosen
        under another session's pressure.
        """
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(dir=str(self.config_dir),
                                       prefix='.llama_config.', suffix='.tmp')
            with os.fdopen(fd, 'w') as f:
                json.dump({k: v for k, v in self.config.items() if k != 'run_mode'},
                          f, indent=2)
            os.replace(tmp, self.config_file)
            tmp = None
            return True
        except Exception as e:
            logger.error(f"Failed to save config: {e}")
            return False
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def get_models_dir(self) -> str:
        """Expose the installer's resolved destination to the existing Admin API."""
        return str(self.installer.models_dir)

    def set_models_dir(self, models_dir) -> dict:
        """Validate and persist future downloads; never move existing weights."""
        if not isinstance(models_dir, str) or not models_dir.strip():
            raise ValueError('models_dir must be a nonempty path')
        if os.environ.get('NUNBA_MODELS_DIR', '').strip():
            raise ValueError('NUNBA_MODELS_DIR controls storage; change that setting first')
        destination = Path(models_dir.strip()).expanduser().resolve()
        destination.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix='.nunba-write-check-', dir=destination)
        os.close(fd)
        os.unlink(probe)
        import shutil
        usage = shutil.disk_usage(destination)
        previous = dict(self.config)
        self.config['models_dir'] = str(destination)
        if self._save_config() is not True:
            self.config = previous
            raise OSError('Could not persist the model storage location')
        self.installer.models_dir = destination
        return {'models_dir': str(destination),
                'free_gb': round(usage.free / (1024 ** 3), 2),
                'total_gb': round(usage.total / (1024 ** 3), 2)}

    @staticmethod
    def _propagate_llm_url(url: str):
        """Set the canonical LLM URL env var and invalidate caches.

        Called after start_server() detects or starts a server.
        Uses set_local_llm_url() from port_registry which validates
        the URL, sets HEVOLVE_LOCAL_LLM_URL, and clears the resolver cache.

        The port registry's own 'llm' port follows it too (#323 A1).
        get_port('llm') reads the variable port_registry.ENV_OVERRIDES names
        for it, and its readers (probe_llm, the watchdog's adopt check, the
        VLM backend's fallback) otherwise dial the default 8080, where
        another program's llama-server may serve another model while ours
        runs on a port of its own (live 12-02: a stray Qwen3-VL-2B there).
        """
        try:
            from core.port_registry import ENV_OVERRIDES, set_local_llm_url
        except ImportError:
            # Fallback if HARTOS not available (standalone Nunba dev)
            os.environ['HEVOLVE_LOCAL_LLM_URL'] = url
            logger.info(f"LLM URL set: {url}")
            return
        set_local_llm_url(url)
        from urllib.parse import urlsplit
        port = urlsplit(url).port
        if port:
            os.environ[ENV_OVERRIDES['llm']] = str(port)

    @staticmethod
    def _caption_server_port() -> int:
        """Port of Nunba's own 0.8B caption server (start_caption_server).

        core.port_registry.get_port('vlm_caption') decides it: HARTOS sends
        that port on vlm_caption.requested, and main.py passes it to
        start_caption_server().  Without HARTOS (standalone Nunba dev) this
        is start_caption_server()'s own rule: HEVOLVE_VLM_CAPTION_PORT, else
        8081.
        """
        try:
            from core.port_registry import get_port
            return get_port('vlm_caption')
        except ImportError:
            pass
        try:
            return int(os.environ.get('HEVOLVE_VLM_CAPTION_PORT') or 8081)
        except ValueError:
            return 8081

    def is_first_run(self) -> bool:
        """Check if this is the first run"""
        return self.config.get("first_run", True)


    def mark_first_run_complete(self):
        """Mark first run as complete"""
        self.config["first_run"] = False
        self._save_config()

    def get_llm_mode(self) -> str:
        """Return 'local', 'cloud', or 'hybrid'.

        LEGACY, backend-only field. The user-facing canonical control is
        ``intelligence_preference`` (resolve_intelligence_preference). Kept for
        the wizard/orchestrator that still write it and for migration; new
        callers should read the resolver, not this.
        """
        return self.config.get('llm_mode', 'local')

    # ── Canonical inference preference ────────────────────────────────────
    # ONE field is the source of truth for "where inference runs" AND "does
    # this node join the central hive relay": intelligence_preference, values
    #   'local_only'    — never leave the box; do NOT join the relay
    #   'auto'          — local-first, escalate to an expert when needed (default)
    #   'hive_preferred'— prefer the hive/hosted expert
    # It is the value the demopage toggle sets and HARTOS already consumes
    # per-request as user_pref. The scattered llm_mode / compute_policy /
    # AICapability.local_only encodings derive from THIS. The relay-join gate
    # and per-request routing both read it, so the toggle and the gate cannot
    # disagree again.
    #
    # SCOPE NOTE: this decides inference routing and hive-relay participation
    # ONLY. It is NOT device admission — a phone's device link (HARTOS
    # 4a06f45e4: kind 'device', per-user delivery, outside node authority) is
    # admitted regardless of this value. 'local_only' must never be read as
    # "refuse device links"; the phone dials the desktop's advertised url no
    # matter where inference runs.
    # The vocabulary itself is defined ONCE, in HARTOS core, and shared with the
    # VLM tier resolver and the /chat validator — a set of string literals
    # duplicated per call site is what let the VLM resolver drift to a second
    # spelling. Fallback keeps standalone Nunba dev (no HARTOS on the path)
    # working, the same shape _propagate_llm_url above uses.
    try:
        from core.intelligence_preference import VALUES as _INTELLIGENCE_PREFS
    except ImportError:
        _INTELLIGENCE_PREFS = ('local_only', 'auto', 'hive_preferred')

    def resolve_intelligence_preference(self) -> str:
        """The node's effective inference preference. Grant-preserving precedence:

        1. an explicit persisted ``intelligence_preference`` — the user's own choice
        2. a DELIBERATE legacy ``llm_mode`` grant, migrated: 'cloud'->'hive_preferred',
           'hybrid'->'auto' (the setup wizard writes these)
        3. default 'auto'

        llm_mode 'local'/unset is the auto-setup DEFAULT, not a deliberate privacy
        grant, so it does NOT pin the node local — a user who wants local sets the
        toggle, which persists intelligence_preference and lands in (1). This is why
        a stale or test-written llm_mode='local' never silently keeps a node off the
        hive.
        """
        pref = self.config.get('intelligence_preference')
        if pref in self._INTELLIGENCE_PREFS:
            return pref
        legacy = self.config.get('llm_mode')
        if legacy == 'cloud':
            return 'hive_preferred'
        if legacy == 'hybrid':
            return 'auto'
        return 'auto'

    def set_intelligence_preference(self, pref: str) -> None:
        """Persist the user's inference-preference choice (the demopage toggle).

        Persisting it (not only localStorage) is what lets the boot-time relay
        gate honor a 'local_only' choice; otherwise a privacy choice is silently
        ignored at boot and the node joins the relay against the user's consent.
        """
        global _PREF_CACHE
        if pref not in self._INTELLIGENCE_PREFS:
            raise ValueError(f"invalid intelligence_preference: {pref!r}")
        self.config['intelligence_preference'] = pref
        self._save_config()
        _PREF_CACHE = pref  # the only writer, so the only invalidator

    @staticmethod
    def cached_intelligence_preference() -> str:
        """The resolved preference, read from disk at most once per process.

        /chat consults the preference on EVERY turn, and constructing
        LlamaConfig costs a mkdir, a LlamaInstaller and a JSON read — real I/O
        on the hottest path. One cache, owned here beside the field rather than
        in the route, invalidated by set_intelligence_preference (the only
        writer). The boot relay gate reads the file directly and is unaffected.
        """
        global _PREF_CACHE
        if _PREF_CACHE is None:
            _PREF_CACHE = LlamaConfig().resolve_intelligence_preference()
        return _PREF_CACHE

    def joins_hive_relay(self) -> bool:
        """True unless the user chose local-only. The one relay-participation gate."""
        return self.resolve_intelligence_preference() != 'local_only'

    def is_cloud_configured(self) -> bool:
        """Check if a cloud provider has been configured via the wizard."""
        return self.config.get('cloud_provider') is not None

    def get_selected_model_preset(self) -> ModelPreset | None:
        """Get the currently selected model preset"""
        index = self.config.get("selected_model_index", 0)
        if 0 <= index < len(MODEL_PRESETS):
            return MODEL_PRESETS[index]
        return None

    def _get_vram_manager(self):
        """Get the global VRAMManager singleton (shared with TTS, vision, etc.)."""
        try:
            from integrations.service_tools.vram_manager import vram_manager
            return vram_manager
        except ImportError:
            return None

    def _chat_model_goes_to_gpu(self) -> bool:
        """Whether a start of the chat model lands on the GPU: the rule the
        start itself applies (it turns use_gpu on when the binary and the
        hardware both support it, then offloads).  The start does not read
        the chat model's mode, and boot starts it whatever the mode, so this
        does not read it either: a node set to cloud with a local model on
        disk spawns it on the GPU like any other (review of 479c110b).  The
        installer learns what its binary supports only
        when it looks for it (is_installed -> find_llama_server), so it is
        asked to look first: on a fresh LlamaConfig the flag is False on
        every machine (review of 66aa8fd2: the hold never came on at boot)."""
        try:
            self.installer.is_installed()
            return bool(self.installer.binary_supports_gpu
                        and self.installer.gpu_available != "none")
        except Exception:
            logger.debug("chat model placement not read", exc_info=True)
            return False

    def set_run_mode(self, mode) -> None:
        """Say the mode the next start runs the chat model in: config['run_mode']
        (projector_offload.md D3), read at the spawn only through _chat_run_mode
        and _mode_flags.  use_gpu stays a read of it: off only for 'cpu_only'.
        The movers: HARTOS model_lifecycle._restart_llm and LlamaLoader.load.
        Never saved (_save_config)."""
        self.config['run_mode'] = mode
        self.config['use_gpu'] = mode != 'cpu_only'

    def _chat_run_mode(self, can_use_gpu: bool = True) -> str:
        """The mode this start runs the chat model in: the CHAT_RUN_MODES mode
        a mover said, where this machine can run the model on its GPU at all
        (``can_use_gpu``); 'cpu_only' where it cannot.  Any other word (the
        orchestrator's fit 'cpu' / 'cpu_offload', or none) runs as every start
        ran before modes: on the GPU where it can, since the spawn turned
        use_gpu back on for a GPU binary on a GPU machine."""
        if not can_use_gpu:
            return 'cpu_only'
        mode = (getattr(self, 'config', None) or {}).get('run_mode')
        return mode if mode in CHAT_RUN_MODES else 'gpu'

    def _mode_flags(self, run_mode, mmproj_path, model_path=None) -> list:
        """The llama-server flags a run mode stands for (projector_offload.md
        D2): the ONE builder, read by the main spawn and the caption spawn.

          * 'gpu': every layer on the GPU (-ngl 99, flash attention, a mixture
            of experts' placement), the projector with them;
          * 'cpu_projector': the same, with the projector in RAM
            (--no-mmproj-offload) and its images capped at the owner's 1024 px
            (--image-max-tokens, projector_image_tokens);
          * 'cpu_only': no layer on the GPU (-ngl 0: the shipped binary's
            default is 'auto', which offloads) and the projector in RAM.

        -ngl and flash attention are written for CUDA only, as before: on Metal
        the binary's own default places the layers."""
        flags = []
        if run_mode in CHAT_MODES_ON_GPU:
            if self.installer.gpu_available == "cuda":
                flags += ["-ngl", "99", "--flash-attn", "on"]
                # A mixture of experts keeps attention on the GPU and its
                # experts in system RAM, which is what lets an 8 GB card serve
                # a 35B: measured, 2.87 GiB of VRAM for a 21.19 GiB model.
                # Dense models get nothing back from here.
                flags += self._moe_args(model_path)
        else:
            flags += ["-ngl", "0"]
        if mmproj_path and run_mode != 'gpu':
            flags.append("--no-mmproj-offload")
            if run_mode == 'cpu_projector':
                tokens = projector_image_tokens(mmproj_path)
                if tokens:
                    flags += ["--image-max-tokens", str(tokens)]
        return flags

    def _record_projector_share(self, mmproj_path, log_path, log_from: int = 0) -> None:
        """Record the projector's share of the chat model with the VRAM manager,
        read at a GPU start (projector_offload.md D1): the projector file plus
        the GPU compute buffer this start logged (``log_path`` from offset
        ``log_from``, where its section begins).  It is the 'cpu_projector'
        need: the 'gpu' need less this.  Best-effort: nothing recorded leaves
        the mode unmeasured, never guessed."""
        vm = self._get_vram_manager()
        if vm is None or not hasattr(vm, 'record_mode_measurement'):
            return
        text = ''
        if log_path:
            try:
                with open(log_path, 'rb') as f:
                    f.seek(int(log_from or 0))
                    text = f.read().decode('utf-8', errors='replace')
            except OSError:
                logger.debug("projector buffer not read from the server log",
                             exc_info=True)
        share = projector_share_gb(mmproj_path, text)
        if not share:
            return
        try:
            from integrations.service_tools.vram_manager import LLM_BUDGET_KEY
            vm.record_mode_measurement(LLM_BUDGET_KEY, 'cpu_projector', share_gb=share)
            logger.info("Projector share recorded: %.3f GiB (file %s%s)", share,
                        ntpath.basename(str(mmproj_path)),
                        ' + logged GPU buffer' if _PROJECTOR_BUFFER_LINE.search(text)
                        else ', no GPU buffer logged')
        except Exception:
            logger.debug("projector share not recorded", exc_info=True)

    def say_where_the_chat_model_goes(self) -> str | None:
        """Tell the shared VRAM manager a start of the chat model is under
        way, in its run mode (_chat_run_mode): a mode on the GPU holds that
        mode's need until the start ends, so a voice or a face that asks
        first does not take it (live 28 Nov 2026 19:51 IST, 8 GB card: a
        3.8 GB voice was placed on the GPU six seconds before the two
        llama-servers).  Returns the mode said, None when nothing was said:
        _chat_model_start_ended is then owed once, with that mode (#324: the
        start says its mode once; where it goes follows from it)."""
        vm = self._get_vram_manager()
        if vm is None or not hasattr(vm, 'llm_start_began'):
            return None
        try:
            mode = self._chat_run_mode(self._chat_model_goes_to_gpu())
            vm.llm_start_began(mode)
            return mode
        except Exception:
            logger.debug("chat model placement not said", exc_info=True)
            return None

    def _chat_model_start_ended(self, started: bool, mode: str | None = None) -> None:
        """Close one say_where_the_chat_model_goes: ``mode`` is the mode it
        said and returned.  The manager ends the hold when the last start
        under way has ended, whatever the ledger row says."""
        vm = self._get_vram_manager()
        if vm is None or not hasattr(vm, 'llm_start_ended'):
            return
        try:
            vm.llm_start_ended(bool(started), mode=mode)
        except Exception:
            logger.warning("chat model placement not closed", exc_info=True)

    def _moe_args(self, model_path) -> list:
        """llama.cpp flags placing a mixture of experts' experts in RAM.

        Delegates the decision to model_catalog.moe_offload_args, which is
        the one answer to "should this model's experts go to CPU" and reads
        it from the GGUF itself. Deciding it here would make a second
        answer, and the three spawn paths in this stack each already carry
        their own copy of `-ngl 99`.

        Best-effort by design: a model that cannot be probed launches
        exactly as it does today, which is the pre-existing behaviour.

        A fresh GPU sample (fresh_free_vram_gb): the main spawn places the
        model before it sizes the context, since the context depends on where
        the experts go, so this no longer reads the sample _derive_ctx_size
        had just forced.
        """
        try:
            from integrations.service_tools.model_catalog import moe_offload_args
            vram = self._get_vram_manager()
            free = fresh_free_vram_gb(vram) if vram else 0.0
            return moe_offload_args(str(model_path), free)
        except Exception as e:
            logger.info("MoE placement probe skipped (%s); launching with "
                        "unchanged flags", e)
            return []

    # ── Cohort-aware draft gate ──────────────────────────────────────────
    # Data-scientist rework (2026-04 ship-gate, commit 2acf21a): the plain
    # 10 GB threshold silently regressed English-only users who had room
    # for draft+Kokoro/Piper but were being denied it. The cohort-aware
    # branch below keeps the draft boot for `lang=en + small-TTS` in the
    # 8–10 GB band while still blocking it for Indic users (whose Parler
    # TTS is ~2 GB and would starve).  See `bench/README.md`.

    # TTS engines whose on-GPU resident cost is ≤ ~2 GB — small enough to
    # coexist with main (~3 GB) + draft (~1 GB) + buffers (~1.5 GB) on an
    # 8 GB card.  Indic Parler (~2 GB *but* loaded alongside vocoder +
    # language-specific projectors) and anything larger is excluded.
    _SMALL_TTS_ENGINES = frozenset({'kokoro', 'piper'})

    @staticmethod
    def _read_preferred_lang() -> str:
        """Read the user's preferred language via the canonical resolver.

        Delegates to `core.user_lang.get_preferred_lang()` which handles
        precedence (file → env → node_identity → 'en') with mtime-based
        caching.  Previously this method inlined its own file read —
        fixed as part of the 2026-04-15 language-source consolidation.
        """
        try:
            from core.user_lang import get_preferred_lang
            return get_preferred_lang()
        except Exception:
            return 'en'

    @staticmethod
    def _read_active_tts() -> str | None:
        """Read the active TTS engine id (e.g. 'kokoro', 'piper', 'indic_parler').

        Uses the tts_engine singleton if importable, else returns None.
        None means "unknown" — callers must treat it conservatively.
        """
        try:
            from tts.tts_engine import get_tts_engine
            inst = get_tts_engine()
            backend = getattr(inst, '_active_backend', None)
            if backend and backend != 'none':
                return str(backend).lower()
        except Exception:
            pass
        return None

    @staticmethod
    def _log_draft_decision(decision: str, lang: str, vram_total: float,
                            vram_free: float, active_tts: str | None,
                            reason: str) -> None:
        """Append one JSON line per boot to draft_decision.jsonl (drift monitor).

        Non-fatal: any I/O error is swallowed — the boot path must never
        crash because we couldn't write a log line.
        """
        try:
            import time as _time

            # The same dir HARTOS's get_boot_decision reads (one resolver).
            from core.platform_paths import get_log_dir
            log_dir = Path(get_log_dir())
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / 'draft_decision.jsonl'
            entry = {
                'ts': _time.time(),
                'decision': decision,                # 'draft_enabled' | 'main_only'
                'lang': lang,
                'vram_total_gb': round(float(vram_total), 2),
                'vram_free_gb': round(float(vram_free), 2),
                'active_tts': active_tts,
                'reason': reason,
            }
            with open(log_path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(entry) + '\n')
        except Exception as e:
            logger.debug(f"draft_decision log skipped: {e}")

    # ── Memoized boot decision (PERF-18 / task #614) ─────────────────────
    # This is a BOOT decision: main.py:641 calls it once and main.py:652
    # starts the draft server on the result.  Nothing re-reads it afterwards
    # to start or stop that server.
    #
    # /backend/health (main.py:3678) also reports it, and that endpoint is
    # polled.  Re-deriving per poll caused two defects, measured live on an
    # 8 GB box over 38.5 h:
    #
    #   1. PERF — 5,528 GPU probes + mkdir + appends to draft_decision.jsonl
    #      (985 KB, one line every ~25 s, unbounded, no rotation), plus two
    #      INFO emits fanned across four log files, from five threads.
    #   2. CORRECTNESS — the gate branches on `free >= 1.0` and free VRAM
    #      fluctuates, so successive polls could report speculation_enabled
    #      true then false while the actual boot state never changed.  Health
    #      must mirror what BOOTED, not re-decide.
    #
    # So: compute once, memoize, and let the boot path force a real decision
    # with refresh=True.  Same fix shape as #597 / #605 / #572.
    _DRAFT_DECISION_CACHE: bool | None = None
    _DRAFT_DECISION_LOCK = threading.Lock()

    @staticmethod
    def reset_draft_decision_cache() -> None:
        """Drop the memoized boot decision so the next call re-derives.

        Used by the test batteries (which sweep many synthetic VRAM rows
        through one process) and available to a boot retry that genuinely
        needs to re-decide.
        """
        with LlamaConfig._DRAFT_DECISION_LOCK:
            LlamaConfig._DRAFT_DECISION_CACHE = None

    @staticmethod
    def should_boot_draft(*, refresh: bool = False) -> bool:
        """Return the draft-boot decision, computing it at most once.

        Args:
            refresh: force a fresh decision against current VRAM and emit a
                new drift-monitor line.  The boot path uses this; polled
                readers (``/backend/health``) must not.

        The lock serialises the boot thread against concurrent health polls
        so the GPU probe and the jsonl append happen exactly once even when
        health beats boot to the first call.
        """
        with LlamaConfig._DRAFT_DECISION_LOCK:
            if not refresh and LlamaConfig._DRAFT_DECISION_CACHE is not None:
                return LlamaConfig._DRAFT_DECISION_CACHE
            decision = LlamaConfig._decide_draft_boot()
            LlamaConfig._DRAFT_DECISION_CACHE = decision
            return decision

    @staticmethod
    def _decide_draft_boot() -> bool:
        """Whether boot pre-starts the 0.8B as a second llama-server beside the
        main model (main.py's caption-server pre-start).

        NOTE on the name: despite "draft", what this gates is the 0.8B CAPTION
        server's pre-start (start_caption_server on :8081).  The 0.8B is the
        low-latency vision caption model and never the chat draft: a draft is
        2B to half the main model and only at >= 10 GB VRAM; under that the
        main model is the draft (owner design, 2026-11-29; HARTOS
        core.port_registry.get_local_draft_url answers the main URL unless
        HEVOLVE_DRAFT_LLM_URL names a separate draft).  The rule below is
        unchanged:

            VRAM >= 10 GB                    → pre-start (any lang, any TTS)
            VRAM in [8,10) GB AND lang=='en' AND active_tts in {kokoro, piper}
                                             → pre-start (small-TTS English cohort)
            otherwise                        → main only at boot (the caption
                                               server starts on its first request)

        Budget math for main + 0.8B + TTS:
            main LLM (Qwen3-4B, Q4)        ~3.0 GB
            0.8B (Qwen3.5-0.8B, Q4)        ~1.0 GB
            mmproj (vision projector)       ~0.3 GB
            llama buffers + KV              ~1.5 GB
            TTS headroom:
                kokoro / piper              ~0.5–1.0 GB   (fits on 8 GB beside the 0.8B)
                indic_parler                ~2.0 GB       (needs 10 GB total)
                cosyvoice                   ~4.0 GB       (needs 10 GB total)
                chatterbox                  ~5.6 GB       (needs 16 GB, no draft anyway)

        Indic users never hit the 8–10 GB fast-path: their TTS ladder
        resolves to indic_parler or F5, both of which blow the budget
        when combined with draft. Falling back to main-only on 8 GB
        for them is by design — it reclaims ~1 GB so Parler loads.

        Every call emits one JSON line to
        ~/Documents/Nunba/logs/draft_decision.jsonl (drift monitor).  Callers
        must reach this through ``should_boot_draft()``, which memoizes it —
        calling it directly per request is what made that file grow by 3,445
        lines/day (task #614).
        """
        # Defaults for the log line if VRAM detection itself fails.
        lang = LlamaConfig._read_preferred_lang()
        active_tts = LlamaConfig._read_active_tts()
        total = 0.0
        free = 0.0

        try:
            from integrations.service_tools.vram_manager import vram_manager
            total = float(vram_manager.get_total_vram())
            free = float(vram_manager.get_free_vram())
            gpu = vram_manager.detect_gpu()

            if not gpu.get('cuda_available'):
                LlamaConfig._log_draft_decision(
                    'main_only', lang, total, free, active_tts, 'no_cuda')
                return False

            # Primary gate: generous VRAM — dual is safe for any cohort.
            if total >= 10.0 and free >= 1.0:
                LlamaConfig._log_draft_decision(
                    'draft_enabled', lang, total, free, active_tts,
                    'vram_ge_10gb')
                logger.info(
                    f"Draft boot decision: total={total:.0f}GB, "
                    f"free={free:.1f}GB → dual (>=10GB primary)")
                return True

            # Cohort-aware fast-path: 8–10 GB English + small TTS.
            if (8.0 <= total < 10.0 and free >= 1.0
                    and lang == 'en'
                    and active_tts in LlamaConfig._SMALL_TTS_ENGINES):
                LlamaConfig._log_draft_decision(
                    'draft_enabled', lang, total, free, active_tts,
                    'cohort_en_small_tts_8to10gb')
                logger.info(
                    f"Draft boot decision: total={total:.0f}GB, "
                    f"free={free:.1f}GB, lang=en, tts={active_tts} "
                    f"→ dual (cohort-aware 8–10GB fast-path)")
                return True

            # Everyone else: main-only.
            #
            # Skip-gate: non-Latin-script langs (all Indic, CJK, Arabic,
            # etc.) skip the 0.8B pre-start entirely.  (Written when the
            # 0.8B was used as a speculative draft: English-dominant, it
            # produced garbled tokens for those scripts.  It is now the
            # caption model only; the rule is unchanged.)  Constant lives
            # in core.constants.NON_LATIN_SCRIPT_LANGS per the DRY fix
            # from an earlier session.
            _skip_draft_langs = None
            try:
                from core.constants import NON_LATIN_SCRIPT_LANGS as _skip_draft_langs
            except Exception:
                pass
            _should_skip_draft = (
                (_skip_draft_langs is not None and lang in _skip_draft_langs)
                or lang != 'en'
            )
            reason = (
                'vram_below_8gb' if total < 8.0
                else 'cohort_indic_or_large_tts' if _should_skip_draft or (
                    active_tts not in LlamaConfig._SMALL_TTS_ENGINES)
                else 'free_vram_too_low'
            )
            LlamaConfig._log_draft_decision(
                'main_only', lang, total, free, active_tts, reason)
            logger.info(
                f"Draft boot decision: total={total:.0f}GB, "
                f"free={free:.1f}GB, lang={lang}, tts={active_tts} "
                f"→ single (main-only; reason={reason})")
            return False

        except Exception as e:
            LlamaConfig._log_draft_decision(
                'main_only', lang, total, free, active_tts, f'exception:{type(e).__name__}')
            return False  # safe default — single model, no wasted startup

    def diagnose(self) -> dict:
        """Comprehensive hardware + software diagnosis for smart auto-start.

        Returns a dict describing GPU state, binary state, model state, mmproj state,
        and a prioritized list of actions needed to get the LLM running.

        Action types:
          'start'             — everything ready, just start the server
          'start_cpu'         — model+binary ready but must run CPU-only (GPU occupied/unavailable)
          'upgrade_binary'    — CPU binary present but GPU is available, download CUDA build
          'downgrade_model'   — current model too big for available VRAM/RAM, need smaller one
          'download_model'    — no model on disk, must download
          'download_mmproj'   — model on disk but vision projector missing
          'install_binary'    — no llama-server found at all
          'download_all'      — neither model nor binary available
        """
        diag = {
            # GPU
            'gpu_detected': False,
            'gpu_type': 'none',        # 'cuda', 'metal', 'none'
            'gpu_name': None,
            'gpu_total_gb': 0.0,
            'gpu_free_gb': 0.0,
            'gpu_occupied': False,      # GPU exists but free < 20% of total
            'ram_gb': 0.0,
            'vram_allocations': {},     # what other models (TTS, vision) hold
            # Binary
            'binary_found': False,
            'binary_path': None,
            'binary_supports_gpu': False,
            'binary_mismatch': None,    # 'need_gpu_build', 'gpu_build_no_gpu', None
            # Model (best for current hardware)
            'best_model_index': None,
            'best_model_name': None,
            'best_model_size_mb': 0,
            'best_model_downloaded': False,
            'best_model_fits_compute': True,
            'mmproj_available': False,
            'mmproj_needed': False,
            # Current configured model (may differ from best)
            'current_model_index': None,
            'current_model_name': None,
            'current_model_downloaded': False,
            'current_model_too_big': False,
            # Budget
            'compute_budget_mb': 0,
            'compute_source': 'ram',    # 'vram' or 'ram'
            # Action
            'action': 'download_all',   # primary action needed
            'actions': [],              # all actions in priority order
            'run_mode': 'cpu',          # 'gpu', 'cpu' — how we'll actually run
            'message': '',
        }

        # ── GPU + compute budget via unified VRAMManager (shared with TTS, vision) ──
        # Whether the main LLM serves now (its port answers, a 503 "loading"
        # included: check_server_type): only then is its ledger row its room.
        _main_port = self.config.get('server_port')
        serving = bool(_main_port) and self.check_server_type(_main_port)[0] in (
            ServerType.NUNBA_MANAGED, ServerType.EXTERNAL_LLAMA)
        vm = self._get_vram_manager()
        if vm:
            gpu_info = vm.detect_gpu()
            diag['gpu_type'] = 'cuda' if gpu_info.get('cuda_available') else (
                'metal' if gpu_info.get('metal_available') else 'none')
            diag['gpu_detected'] = diag['gpu_type'] != 'none'
            diag['gpu_name'] = gpu_info.get('name')
            diag['gpu_total_gb'] = gpu_info.get('total_gb', 0.0)
            # Use get_free_vram() — accounts for TTS/vision/other allocations
            diag['gpu_free_gb'] = round(vm.get_free_vram(), 2)
            diag['llm_room_gb'] = round(main_llm_room_gb(vm, serving), 2)
            diag['vram_allocations'] = vm.get_allocations()  # what other models hold
        else:
            if self.installer.gpu_available != 'none':
                diag['gpu_detected'] = True
                diag['gpu_type'] = self.installer.gpu_available

        # GPU is "occupied" if <20% of total is room for the main LLM (TTS,
        # vision, or external model); the main LLM's own memory is its room
        # (main_llm_room_gb), never "another model".
        if diag['gpu_detected'] and diag['gpu_total_gb'] > 0:
            free_pct = diag.get('llm_room_gb', diag['gpu_free_gb']) / diag['gpu_total_gb']
            diag['gpu_occupied'] = free_pct < 0.20

        # ── RAM ────────────────────────────────────────────────────
        try:
            import psutil
            diag['ram_gb'] = round(psutil.virtual_memory().available / (1024 ** 3), 2)
        except Exception:
            diag['ram_gb'] = 4.0

        # ── Compute budget via VRAMManager (public API) ────────
        # The main LLM's room, not the free VRAM alone (main_llm_room_gb): a
        # model that is serving is never "too big" for its own memory.
        try:
            from integrations.service_tools.vram_manager import vram_manager
            gpu = vram_manager.detect_gpu()
            free_vram = main_llm_room_gb(vram_manager, serving)
            gpu_available = gpu.get('cuda_available', False) or gpu.get('metal_available', False)
            if gpu_available and free_vram > 0.5:
                budget_mb = int(free_vram * 1024)
                source = 'vram'
            else:
                import psutil
                budget_mb = int(psutil.virtual_memory().available / (1024 * 1024) / 2)
                source = 'ram'
        except Exception:
            budget_mb = 2000
            source = 'ram'
        diag['compute_budget_mb'] = budget_mb
        diag['compute_source'] = source
        diag['run_mode'] = 'gpu' if source == 'vram' else 'cpu'

        # ── Binary detection ───────────────────────────────────────
        llama_server = self.installer.find_llama_server(check_system_first=True)
        if llama_server:
            diag['binary_found'] = True
            diag['binary_path'] = llama_server
            # Check if binary has GPU support (CUDA DLLs next to it)
            from pathlib import Path as _P
            bin_dir = _P(llama_server).parent
            cuda_dlls = list(bin_dir.glob("ggml-cuda*.dll")) + list(bin_dir.glob("ggml-cuda*.so"))
            if cuda_dlls:
                diag['binary_supports_gpu'] = True
            elif "darwin" in self.installer.os_name:
                diag['binary_supports_gpu'] = True  # Metal on macOS
            # Detect mismatches
            if diag['gpu_detected'] and not diag['binary_supports_gpu'] and diag['gpu_type'] == 'cuda':
                diag['binary_mismatch'] = 'need_gpu_build'
            elif not diag['gpu_detected'] and diag['binary_supports_gpu'] and diag['gpu_type'] != 'metal':
                diag['binary_mismatch'] = 'gpu_build_no_gpu'

        # ── Best model selection via orchestrator catalog ──────
        # A saved choice is the model, and what this names: auto_setup starts
        # it with its full share, never "a smaller model" (#323; rv_323n F4,
        # the card said "Selecting a smaller model" while the 4B started).
        # At first run, no choice yet, the orchestrator picks.
        _choice = self._model_choice()
        best_idx = (_choice if _choice is not None
                    else self.config.get('selected_model_index', 0))
        try:
            entry = None
            if _choice is None:
                from models.orchestrator import get_orchestrator
                entry = get_orchestrator().select_best('llm')
            if entry:
                # Match catalog entry back to MODEL_PRESETS index
                for i, p in enumerate(MODEL_PRESETS):
                    if p.display_name == entry.name or p.file_name == entry.files.get('model', ''):
                        best_idx = i
                        break
        except Exception:
            pass
        best_preset = MODEL_PRESETS[best_idx] if best_idx < len(MODEL_PRESETS) else MODEL_PRESETS[0]
        diag['best_model_index'] = best_idx
        diag['best_model_name'] = best_preset.display_name
        diag['best_model_size_mb'] = best_preset.size_mb
        diag['best_model_downloaded'] = self.installer.get_model_path(best_preset) is not None
        diag['best_model_fits_compute'] = best_preset.size_mb <= diag['compute_budget_mb']
        diag['mmproj_needed'] = best_preset.has_vision and bool(best_preset.mmproj_file)
        if diag['mmproj_needed']:
            diag['mmproj_available'] = self.installer.get_mmproj_path(best_preset) is not None

        # ── Compute-fit ↔ downloaded coherence ─────────────────────
        # The compute-best model may not be on disk (only a smaller model was
        # ever downloaded on this box).  Advertising / booting the bigger "best" would
        # (a) show the wrong model on the setup card and (b) let auto_load try
        # to start a model that isn't downloaded while a fitting one is.  Prefer
        # the largest DOWNLOADED model that fits — the SAME helper auto_setup
        # uses (live disk check), no parallel selection.
        if not diag['best_model_downloaded']:
            alt_idx = self._find_best_downloaded_model(diag['compute_budget_mb'])
            if alt_idx is not None and alt_idx != best_idx:
                best_idx = alt_idx
                best_preset = MODEL_PRESETS[best_idx]
                diag['best_model_index'] = best_idx
                diag['best_model_name'] = best_preset.display_name
                diag['best_model_size_mb'] = best_preset.size_mb
                diag['best_model_downloaded'] = True
                diag['best_model_fits_compute'] = (
                    best_preset.size_mb <= diag['compute_budget_mb'])
                diag['mmproj_needed'] = (
                    best_preset.has_vision and bool(best_preset.mmproj_file))
                diag['mmproj_available'] = (
                    self.installer.get_mmproj_path(best_preset) is not None
                    if diag['mmproj_needed'] else False)

        # ── Build-version check (existing binary, build number floor) ──
        # If a binary is already installed and no CPU/CUDA mismatch was
        # detected above, also check whether the build number meets the
        # selected model's MIN_LLAMACPP_BUILD floor.  When it doesn't,
        # reuse the same 'need_gpu_build' mismatch token so the existing
        # upgrade path (auto_setup → upgrading_binary → try_download_prebuilt)
        # downloads the latest GitHub release — which is by definition at
        # or above the floor.  Without this, an existing-but-too-old
        # binary leaves auto_setup blind: no action is appended and the
        # wizard never surfaces an upgrade card.
        if diag['binary_found'] and not diag['binary_mismatch']:
            # Re-resolve version-aware now that the preset (and therefore its
            # build floor) is known.  The detection at the top of this method
            # runs preset-blind and takes the first-existing candidate, so a
            # stale system/trueflow copy would be measured instead of the
            # Nunba-managed one that actually satisfies the floor.  Passing
            # that stale path made this check report "too old", set
            # need_gpu_build, and re-download llama.cpp on EVERY boot while a
            # satisfying build sat unused on disk.  Same resolver the spawn
            # path uses, so diag and the server agree on one binary.
            if best_preset.min_build is not None:
                _aware = self.installer.find_llama_server(
                    check_system_first=True, min_build=best_preset.min_build)
                if _aware:
                    diag['binary_path'] = _aware
            is_compat, cur_ver, req_ver = self.installer.check_version_for_model(
                best_preset, llama_server_path=diag['binary_path'])
            if not is_compat and req_ver is not None:
                diag['binary_mismatch'] = 'need_gpu_build'
                diag['binary_current_build'] = cur_ver
                diag['binary_required_build'] = req_ver

        # ── Current configured model ──────────────────────────────
        cur_idx = self.config.get('selected_model_index', 0)
        if 0 <= cur_idx < len(MODEL_PRESETS):
            cur_preset = MODEL_PRESETS[cur_idx]
            diag['current_model_index'] = cur_idx
            diag['current_model_name'] = cur_preset.display_name
            diag['current_model_downloaded'] = self.installer.get_model_path(cur_preset) is not None
            diag['current_model_too_big'] = cur_preset.size_mb > diag['compute_budget_mb']

        # ── Determine actions ──────────────────────────────────────
        actions = []

        if not diag['binary_found']:
            actions.append('install_binary')

        if diag['binary_mismatch'] == 'need_gpu_build':
            actions.append('upgrade_binary')

        # If best model is downloaded, check if it actually fits
        if diag['best_model_downloaded']:
            if not diag['best_model_fits_compute'] and _choice is None:
                # Model on disk but too big for current compute — find one that fits
                # (first run only: a saved choice keeps its model, #323)
                actions.append('downgrade_model')
            elif diag['mmproj_needed'] and not diag['mmproj_available']:
                actions.append('download_mmproj')
            # If model + binary are ready
            if not actions or actions == ['upgrade_binary']:
                if diag['gpu_occupied'] or (diag['gpu_detected'] and not diag['binary_supports_gpu']):
                    actions.append('start_cpu')
                else:
                    actions.append('start')
        else:
            # Model not downloaded — check if a different downloaded model fits
            found_alternative = False
            for i, preset in enumerate(MODEL_PRESETS):
                if preset.size_mb <= diag['compute_budget_mb'] and self.installer.get_model_path(preset):
                    found_alternative = True
                    break
            if found_alternative:
                # We have an alternative model that fits — use it
                if diag['gpu_occupied']:
                    actions.append('start_cpu')
                else:
                    actions.append('start')
            else:
                actions.append('download_model')

        diag['actions'] = actions
        diag['action'] = actions[0] if actions else 'start'

        # ── Human-readable message ─────────────────────────────────
        msgs = {
            'start': f'{best_preset.display_name} is ready — starting with {diag["run_mode"].upper()}.',
            'start_cpu': (
                f'GPU is {"occupied by another model" if diag["gpu_occupied"] else "not available"}. '
                f'Starting {best_preset.display_name} in CPU mode.'),
            'upgrade_binary': (
                f'GPU detected ({diag["gpu_name"] or diag["gpu_type"]}) '
                f'but llama.cpp is CPU-only. Upgrading to CUDA build.'),
            'downgrade_model': f'{best_preset.display_name} ({best_preset.size_mb}MB) is too big for '
                               f'{diag["compute_budget_mb"]}MB budget. Selecting a smaller model.',
            'download_model': f'No suitable model found on disk. Recommend downloading '
                              f'{best_preset.display_name} ({best_preset.size_mb}MB).',
            'download_mmproj': (
                f'{best_preset.display_name} found but vision projector '
                f'(mmproj) is missing. Downloading it.'),
            'install_binary': 'llama.cpp server not found. Installing it.',
            'download_all': 'No local LLM setup found. Need to download model and install llama.cpp.',
        }
        diag['message'] = msgs.get(diag['action'], '')

        return diag

    def auto_setup(self, progress_callback=None, model_index=None) -> dict:
        """Smart auto-setup: diagnose hardware, handle all edge cases, start server.

        Handles:
          - GPU binary + no GPU → CPU mode
          - CPU binary + GPU available → upgrade binary then start with GPU
          - GPU occupied by non-completion model → CPU mode
          - Model on disk but too big for available VRAM → select smaller model
            (first run only: a saved choice keeps its model; its room is made,
            else it runs lower on the run-mode ladder, #323)
          - Model available, no binary → install binary
          - Neither available → download both
          - mmproj missing → download just mmproj
          - GPU is small but big model on disk → download right-sized model
            (first run only, as above)

        Args:
            progress_callback: Optional callable(stage: str, progress: float)
            model_index: Optional int — override model selection (from frontend card)

        Returns:
            dict with keys: success, model_name, gpu_mode, message, diagnosis
        """
        # ── 0. Check for existing LLM servers first ─────────────────
        # Reuse existing llama.cpp/Ollama/LM Studio instead of starting a new one
        if progress_callback:
            progress_callback('scanning', 0.02)

        # The person's choice, when one is made: it is what starts, with its
        # full share (step 1), and a server found running never replaces it
        # (#323).  ``serve``: the model a start serves for it now (its own
        # weights, else one on disk for this run only, ``stand_in``).  At
        # first run there is no choice: a found server is judged against the
        # configured model, and the diagnosis picks below.
        choice_idx = self._model_choice(model_index)
        choice = MODEL_PRESETS[choice_idx] if choice_idx is not None else None
        if choice is not None:
            serve, _serve_path, stand_in = self._model_to_serve(choice)
        else:
            serve, stand_in = self.get_selected_model_preset() or MODEL_PRESETS[0], False
        _kept = {}      # port -> _keep_main_server's latest verdict in this run

        # Step 0: the main port, read before the scan (_main_serving_now: a
        # start under way is waited out, a model still loading is waited for,
        # and our own start of another model is stopped).  Where the room is
        # sized the port is read again, and that read is the one used.  Only
        # the main port: the caption server on its own port is never taken
        # for the main LLM.
        self._main_serving_now(serve, _kept)

        existing = scan_existing_llm_endpoints()
        if not existing:
            existing = scan_openai_compatible_ports()

        # A server on a port the main model is looked for on is reused only
        # when it is ours and serves the choice (_keep_main_server, #323).
        # Anything else found there is not reused: the start below runs the
        # choice.  Live 12-02: the scan found a stray Qwen3-VL-2B on :8080 (the
        # resolver dials the registry's 8080).  Another program's LLM on a port
        # of its own (Ollama, LM Studio) is reused as before, and records no
        # choice.
        from urllib.parse import urlsplit
        if existing:
            _ex_port = urlsplit(existing['base_url']).port
            if _ex_port in self._main_port_candidates():
                if _ex_port not in _kept:
                    _kept[_ex_port] = self._keep_main_server(_ex_port, serve)
                if _kept[_ex_port] != 'ours':
                    logger.info(f"Auto-setup: {existing['name']} on :{_ex_port} is not "
                                f"reused ({_kept[_ex_port]}); {serve.display_name} starts")
                    existing = None

        if existing:
            logger.info(f"Found existing LLM: {existing['name']} at {existing['base_url']}")
            self.api_base = existing['base_url'] + '/v1'
            self.config['llm_mode'] = 'local'
            self.config['custom_api_base'] = existing['base_url']
            # A server found running never writes the choice (#323): one of
            # ours is reused only when it already serves it.
            self._save_config()
            if progress_callback:
                progress_callback('ready', 1.0)
            return {
                'success': True,
                'model_name': existing['name'],
                'gpu_mode': True,
                'message': f"Using existing {existing['name']}",
                'diagnosis': {'action': 'reuse_existing', 'endpoint': existing},
            }

        diag = self.diagnose()
        logger.info(f"Auto-setup diagnosis: action={diag['action']}, actions={diag['actions']}, "
                    f"run_mode={diag['run_mode']}, gpu={diag['gpu_type']}, "
                    f"budget={diag['compute_budget_mb']}MB")

        if progress_callback:
            progress_callback('diagnosing', 0.05)

        # ── 1. Resolve model selection ─────────────────────────────
        # A choice is what starts, with its full share (#323 B; owner 12-02:
        # "we cannot compromise on main mod3l startup , so priority shd have
        # given 4b it full share isnt"): its room is made, else it starts lower
        # on the run-mode ladder (_make_room_for).  It is never switched for a
        # smaller model, and nothing it did not choose is downloaded; its
        # weights missing, a model on disk answers for this run only (``serve``,
        # _model_to_serve).  ``chosen_mode``: the run mode its room gave.
        # The room is sized from the main port as it is now, not as step 0 saw
        # it: a start that ended since (the boot's own, another setup's) now
        # serves, and a model that serves holds its room (#349).  Live 12-06:
        # step 0 read "not running" at 11:44:20 IST, the scan ran until
        # 11:44:49, the 4B the boot started was serving by 11:45:03, and it
        # was booked to 'cpu_only' from that 43 s old read while it ran on
        # the GPU (-ngl 99).
        _main_serving = self._main_serving_now(serve, _kept)
        chosen_mode = None
        _evicted = []      # the rows evicted for it: told of, or given back, after the start
        if choice is not None:
            preset = serve
            model_idx = next(i for i, p in enumerate(MODEL_PRESETS) if p is serve)
            chosen_mode, _evicted = self._make_room_for(preset, _main_serving)
        else:
            # First run, no choice yet: the diagnosis picks.  Dynamic
            # VRAM-aware: reserve VRAM for other models (TTS, STT, VLM) that
            # will coexist on the same GPU. Pick the largest LLM that fits.
            if model_index is not None and 0 <= model_index < len(MODEL_PRESETS):
                model_idx = model_index
            elif 'downgrade_model' in diag['actions']:
                model_idx = self._find_best_fitting_model(diag['compute_budget_mb'])
                logger.info(f"Downgraded model selection: {MODEL_PRESETS[model_idx].display_name} "
                            f"(fits {diag['compute_budget_mb']}MB budget)")
            else:
                model_idx = diag['best_model_index']

            # VRAM coexistence: the main LLM's room (main_llm_room_gb) is the
            # real budget: everything else loaded on the GPU counts as used, the
            # main LLM's own memory does not.
            preset = MODEL_PRESETS[model_idx]
            try:
                vram_mgr = self._get_vram_manager()
                if vram_mgr:
                    free_gb = main_llm_room_gb(vram_mgr, _main_serving)
                    if free_gb > 0:
                        available_mb = int(free_gb * 1024)
                        if preset.size_mb > available_mb:
                            better_idx = self._find_best_fitting_model(available_mb)
                            if better_idx != model_idx:
                                logger.info(
                                    f"VRAM {free_gb:.1f}GB free: "
                                    f"{preset.display_name} ({preset.size_mb}MB) too large, "
                                    f"selecting {MODEL_PRESETS[better_idx].display_name}")
                                model_idx = better_idx
                                preset = MODEL_PRESETS[model_idx]
            except Exception as _e:
                logger.debug(f"VRAM coexistence check skipped: {_e}")

        # ── 2. Ensure model is on disk ─────────────────────────────
        if progress_callback:
            progress_callback('checking_model', 0.1)

        model_path = self.installer.get_model_path(preset)
        if not model_path:
            # Model not on disk — can we use an alternative that IS downloaded?
            # Not for a choice: a model on disk was already taken in step 1
            # (_model_to_serve), so none is here, and the choice's own file is
            # what is fetched (#323).
            alt_idx = (None if choice is not None
                       else self._find_best_downloaded_model(diag['compute_budget_mb']))
            if alt_idx is not None:
                logger.info(f"Using already-downloaded model: {MODEL_PRESETS[alt_idx].display_name}")
                model_idx = alt_idx
                preset = MODEL_PRESETS[model_idx]
                model_path = self.installer.get_model_path(preset)
            else:
                # Must download.  The person's own Auto Setup is the yes; the
                # download is held to the room on disk first, the caption
                # model's room check (model_files_room, #323 C / F1).
                _m, _n, _verdict, _why = model_files_room(self.installer, preset)
                if _verdict == 'no_room':
                    message = f"{preset.display_name} was not downloaded: {_why}"
                    logger.warning(message)
                    return {
                        'success': False,
                        'model_name': preset.display_name,
                        'gpu_mode': diag['run_mode'] == 'gpu',
                        'message': message,
                        'diagnosis': diag,
                    }
                if progress_callback:
                    progress_callback('downloading_model', 0.15)
                logger.info(f"Auto-setup: downloading {preset.display_name}...")
                success = self.installer.download_model(preset, progress_callback=progress_callback)
                if not success:
                    return {
                        'success': False,
                        'model_name': preset.display_name,
                        'gpu_mode': diag['run_mode'] == 'gpu',
                        'message': f'Failed to download {preset.display_name}',
                        'diagnosis': diag,
                    }
                model_path = self.installer.get_model_path(preset)

        # ── 3. Ensure mmproj for vision models ─────────────────────
        if preset.has_vision and preset.mmproj_file:
            mmproj_path = self.installer.get_mmproj_path(preset)
            if not mmproj_path:
                # Held to the room on disk first, as the weights are (#323 C / F1).
                _m, _n, _verdict, _why = model_files_room(self.installer, preset)
                if _verdict == 'no_room':
                    logger.warning(f"The image projector of {preset.display_name} was not "
                                   f"downloaded: {_why}")
                else:
                    if progress_callback:
                        progress_callback('downloading_mmproj', 0.4)
                    logger.info(f"Auto-setup: downloading vision projector for {preset.display_name}...")
                    self._download_mmproj_only(preset)

        # ── 4. Ensure llama.cpp binary ─────────────────────────────
        if progress_callback:
            progress_callback('checking_binary', 0.5)

        llama_server = self.installer.find_llama_server(check_system_first=True)
        _binary_on_cpu = False      # the binary cannot run a model on the GPU here

        # Case: CPU binary but GPU available → try upgrade
        if llama_server and diag['binary_mismatch'] == 'need_gpu_build':
            if progress_callback:
                progress_callback('upgrading_binary', 0.55)
            logger.info("Upgrading llama.cpp to CUDA build...")
            try:
                upgraded = self.installer.try_download_prebuilt()
                _upgrade_err = None
            except Exception as _e:
                upgraded = False
                _upgrade_err = _e
            if upgraded and self.installer.binary_supports_gpu:
                llama_server = self.installer.find_llama_server(check_system_first=True)
                diag['run_mode'] = 'gpu'
                logger.info("Successfully upgraded to CUDA build")
            else:
                _reason = (f'network/disk error: {_upgrade_err!r}'
                           if _upgrade_err is not None
                           else 'try_download_prebuilt returned False (no '
                                'matching prebuilt asset, github unreachable, '
                                'or write-permission denied on install dir)')
                logger.warning(
                    f"FALLBACK: llama.cpp upgrade failed — {_reason}. "
                    f"Continuing with installed binary "
                    f"(b{diag.get('binary_current_build')}); "
                    f"_do_start_server will warn-and-proceed for any "
                    f"min_build floor mismatch (build-gated features like "
                    f"MTP / spec-ngram are suppressed). Auto-setup will "
                    f"retry the upgrade on next launch."
                )
                diag['run_mode'] = 'cpu'
                _binary_on_cpu = True

        # Case: no binary at all
        if not llama_server:
            if progress_callback:
                progress_callback('installing_binary', 0.6)
            logger.info("Auto-setup: installing llama.cpp...")
            success = self.installer.install_llama_cpp()
            if not success:
                return {
                    'success': False,
                    'model_name': preset.display_name,
                    'gpu_mode': False,
                    'message': 'Failed to install llama.cpp',
                    'diagnosis': diag,
                }
            llama_server = self.installer.find_llama_server(check_system_first=True)

        # ── 5. Final run_mode decision ─────────────────────────────
        # GPU binary + no GPU hardware → CPU mode
        if diag['binary_mismatch'] == 'gpu_build_no_gpu':
            diag['run_mode'] = 'cpu'
            _binary_on_cpu = True

        if chosen_mode is not None:
            # The chosen model's mode is the answer its room gave in step 1,
            # not the occupied and too-big switches below, which put the
            # owner's 4B off its GPU share (#323 B).  A binary that cannot use
            # the GPU still runs it on the CPU.
            if _binary_on_cpu:
                chosen_mode = 'cpu_only'
            diag['run_mode'] = 'gpu' if chosen_mode in CHAT_MODES_ON_GPU else 'cpu'
        else:
            # GPU occupied → CPU mode
            if diag['gpu_occupied']:
                diag['run_mode'] = 'cpu'
                logger.info(f"GPU occupied ({diag['gpu_free_gb']:.1f}/{diag['gpu_total_gb']:.1f}GB free) — CPU mode")

            # Model too big for VRAM even though GPU available → CPU mode
            if diag['run_mode'] == 'gpu' and preset.size_mb > diag['compute_budget_mb']:
                diag['run_mode'] = 'cpu'
                logger.info(f"Model {preset.size_mb}MB > budget {diag['compute_budget_mb']}MB — CPU mode")

        # ── 6. Apply run_mode to config ────────────────────────────
        # The model CHOICE (selected_model_index) is not written here: it is
        # saved below only once a server is serving it.  Written before the
        # start, a start that then failed (or that reused a server already on
        # the port, which _do_start_server saves the config for) left a model
        # nothing runs as the next launch's model: live 27 Nov 2026 11:55-
        # 11:56 IST, the 2B was saved, its start timed out ("Server start by
        # another process timed out"), and the 4B kept serving (D20).
        # The run mode is set for the start to read (start_server takes the GPU or
        # CPU path from config['use_gpu']) and is kept only when a server serves:
        # a start that fails puts these back as they were, and saves that, since
        # the start path saves the config on its own along the way (a port
        # change, a fallback model, the GPU auto-enable).  Saved before the
        # start, a failed CPU-mode start left use_gpu=False for the next launch
        # although nothing ever served on the CPU (review of 6d332d89, P1).
        _kept_keys = ('first_run', 'llm_mode', 'use_gpu', 'selected_model_index', 'run_mode')
        _before_start = {k: self.config[k] for k in _kept_keys if k in self.config}
        self.config['first_run'] = False
        self.config['llm_mode'] = 'local'
        if chosen_mode is not None:
            self.set_run_mode(chosen_mode)      # use_gpu follows: off only for 'cpu_only'
        else:
            self.config['use_gpu'] = (diag['run_mode'] == 'gpu')

        # ── 7. Start server ────────────────────────────────────────
        if progress_callback:
            progress_callback('starting', 0.85)

        started = self.start_server(model_preset=preset)
        if started:
            self._save_config()
        else:
            for k in _kept_keys:
                if k in _before_start:
                    self.config[k] = _before_start[k]
                else:
                    self.config.pop(k, None)
            self._save_config()

        # The rows evicted to make its room (step 1; rv_323n F3, owner 11-29:
        # tell the person compute is rerouted): told of once it holds the GPU,
        # given back when it does not (a failed start, or one lower on the
        # ladder), as ModelOrchestrator.load does with its own swaps
        # (_tell_rerouted, the lifecycle's undo_swap).
        if _evicted:
            if started and diag['run_mode'] == 'gpu':
                try:
                    from integrations.service_tools.model_orchestrator import ModelOrchestrator
                    one = len(_evicted) == 1
                    ModelOrchestrator._tell_rerouted(None, [], message=(
                        f"{', '.join(_evicted)} {'is' if one else 'are'} paused so "
                        f"{preset.display_name} can use the GPU. {'It comes' if one else 'They come'} "
                        f"back once that has been idle for a while."))
                except Exception:
                    logger.exception("the rerouting notice for the main model was not shown")
            else:
                try:
                    from integrations.service_tools.model_lifecycle import get_model_lifecycle_manager
                    back = get_model_lifecycle_manager().undo_swap('llm')
                    logger.info(f"Room made for {preset.display_name} given back "
                                f"(it does not hold the GPU); restarted: {back or 'none'}")
                except Exception:
                    logger.exception("the rows evicted for the main model were not given back")

        # ── 7b. Record what the server actually serves ──────────────
        # start_server is also True when another process's start finished
        # first, which need not be serving this preset.  The server itself
        # says what it serves, so that model (when it is a known preset) is
        # what step 8 books.  It is saved as the choice only when it is the
        # choice, or at first run the diagnosis's pick: a model answering for
        # this run only, or one served in place of the choice, never becomes
        # it (#323).  Not identified: the saved choice is left as it was,
        # never set to a preset nothing was seen serving.
        if started:
            _serve_port = self.config.get('server_port')
            _served_idx = None
            if _serve_port and self._wait_until_serving(_serve_port,
                                                        timeout=MODEL_LOAD_WAIT_S):
                _served_idx = self._served_preset_index(_serve_port)
            if _served_idx is not None:
                if _served_idx != model_idx:
                    logger.info(f"Auto-setup: :{_serve_port} serves "
                                f"{MODEL_PRESETS[_served_idx].display_name}, not "
                                f"{preset.display_name}")
                model_idx = _served_idx
                preset = MODEL_PRESETS[model_idx]
                if stand_in or (choice_idx is not None and _served_idx != choice_idx):
                    logger.info(f"Auto-setup: {preset.display_name} answers for now; the "
                                f"choice stays {choice.display_name}")
                else:
                    self.config['selected_model_index'] = model_idx
                    self._save_config()
            else:
                logger.info(f"Auto-setup: the model served on :{_serve_port} was not "
                            f"identified as a known model; the saved model "
                            f"choice is left unchanged")
            if stand_in:
                publish_setup_progress({
                    'job_type': 'chat_model',
                    'model_name': preset.display_name,
                    'status': 'done',
                    'complete': True,
                    'message': self._answering_for_now(choice, preset),
                })
                # The chosen model's missing files come back where they fit,
                # without asking: required setup (#323 C; owner 12-03).
                self._offer_the_chosen_model(choice, preset)

        # ── 8. Register VRAM allocation (so TTS/vision see the LLM's reservation) ──
        # Canonical key 'llm' — idempotent, same key used by ModelOrchestrator
        if started and diag['run_mode'] == 'gpu':
            vm = self._get_vram_manager()
            if vm:
                # Same unit as every other VRAM figure (GiB, measured from the
                # file) — this row is what TTS/STT/vision subtract when they
                # decide whether they fit, so a 133 MB overstatement here
                # propagates into their decisions too.  The spawn inside
                # start_server may just have measured this file on the card
                # (a --cpu-moe mixture of experts takes far less than its
                # file); that figure is kept, as the reused-server path keeps
                # it.  Measured 2026-11-18 by rv_b9: 2.910 booked at spawn,
                # then 2.712 (the file size) written over it here.
                if llm_vram_measured_for(vm, self.installer.get_model_path(preset)):
                    logger.info("VRAM allocation kept: llm = %.3fGiB (measured "
                                "when the server started)", vm._allocations['llm'])
                else:
                    model_gb = model_size_gib(preset, installer=self.installer)
                    book_llm_vram(vm, model_gb)
                    logger.info(f"Registered VRAM allocation: llm = {model_gb:.3f}GiB")

        mode_label = 'GPU' if diag['run_mode'] == 'gpu' else 'CPU'
        if started:
            msg = f'{preset.display_name} is running ({mode_label})'
            if diag['gpu_occupied']:
                msg += ' — GPU was occupied, using CPU'
            elif diag['binary_mismatch'] == 'need_gpu_build' and diag['run_mode'] == 'cpu':
                msg += ' — CUDA upgrade failed, using CPU'
        else:
            msg = f'Server failed to start ({preset.display_name}, {mode_label})'

        return {
            'success': started,
            'model_name': preset.display_name,
            'model_index': model_idx,
            'gpu_mode': diag['run_mode'] == 'gpu',
            'run_mode': diag['run_mode'],
            'size_mb': preset.size_mb,
            'message': msg,
            'diagnosis': diag,
        }

    def _find_best_fitting_model(self, budget_mb: int) -> int:
        """Find the largest Qwen3.5 model that fits within the compute budget."""
        best_idx = 1  # Qwen3.5-2B as safe minimum
        best_size = 0
        for i, preset in enumerate(MODEL_PRESETS):
            if preset.size_mb <= budget_mb and preset.size_mb > best_size:
                best_idx = i
                best_size = preset.size_mb
        return best_idx

    def _find_best_downloaded_model(self, budget_mb: int) -> int | None:
        """Find the largest already-downloaded model that fits the budget."""
        best_idx = None
        best_size = 0
        for i, preset in enumerate(MODEL_PRESETS):
            if preset.size_mb <= budget_mb and self.installer.get_model_path(preset):
                if preset.size_mb > best_size:
                    best_idx = i
                    best_size = preset.size_mb
        return best_idx

    # ── The chosen main model and its share (#323) ─────────────────────────

    def _model_choice(self, model_index=None):
        """The person's choice of main model (#323): ``model_index`` when one
        was picked now, else the saved selected_model_index.  None at first
        run: no choice is made yet, so the diagnosis picks and the first start
        that serves records it (auto_setup step 7b)."""
        if self.is_first_run():
            return None
        for idx in (model_index, self.config.get('selected_model_index')):
            if isinstance(idx, int) and 0 <= idx < len(MODEL_PRESETS):
                return idx
        return None

    def _model_to_serve(self, preset):
        """(preset, model_path, stand_in) for a start of ``preset``: its own
        weights when they are on disk; else the first downloaded preset, which
        answers for this run only (stand_in True) and is never saved as the
        choice (#323, the reviewer's recommendation on the open question: the
        choice stays the person's).  Nothing on disk: (preset, None, False)."""
        path = self._servable_path(preset)
        if path:
            return preset, path, False
        logger.warning(f"Model not found: {preset.display_name} — scanning for alternatives")
        for alt in MODEL_PRESETS:
            alt_path = self._servable_path(alt)
            if alt_path:
                logger.info(f"Found downloaded model: {alt.display_name}; it answers for "
                            f"this run only and the choice stays {preset.display_name}")
                return alt, alt_path, True
        return preset, None, False

    def _servable_path(self, preset):
        """The weights of ``preset`` when it can start from this disk: they
        are complete, and so is its engram n-gram table when it ships one.
        The engram is its second shard and the model does not load without
        it, where a missing projector only leaves it without vision.  None
        otherwise; the chosen model's missing file is then fetched by the
        stand-in's path (#323 C), whose room check counts it."""
        path = self.installer.get_model_path(preset)
        if (path and getattr(preset, 'engram_file', None)
                and not self.installer.get_engram_path(preset)):
            logger.warning(f"{preset.display_name}: its weights are on disk but its "
                           f"engram {preset.engram_file} is not; it cannot start without it")
            return None
        return path

    @staticmethod
    def _answering_for_now(chosen, answering) -> str:
        """The setup card's line while ``answering`` stands in for ``chosen``
        (#323)."""
        return (f"{chosen.display_name}, the model you chose, is not on this computer, "
                f"so {answering.display_name} is answering for now. Your choice stays "
                f"{chosen.display_name}.")

    @staticmethod
    def _mark_main_model_loaded(display_name: str, on_gpu: bool) -> None:
        """Tell the orchestrator the main model serves: notify_loaded marks
        its catalog row loaded on the GPU or the CPU, books it and registers
        it with the lifecycle.  Every start that ends with the model serving
        says it: a server kept (the reuse branch) and a server spawned.  The
        spawn did not, so after a cold boot no llm row was loaded and the
        bootstrap's guard (language_bootstrap._serving_entry) never saw the
        4B serving (#323, rv_7b8d F-B)."""
        from models.orchestrator import get_orchestrator
        device = 'gpu' if on_gpu else 'cpu'
        get_orchestrator().notify_loaded('llm', display_name, device=device)
        logger.info(f"Catalog synced: LLM '{display_name}' marked as loaded on {device}")

    def _make_room_for(self, preset, serving: bool):
        """The run mode the chosen main model starts in, once its room is made
        (#323 B).  Owner 12-02: "we cannot compromise on main mod3l startup ,
        so priority shd have given 4b it full share isnt".

          1. Its room (main_llm_room_gb; ``serving``: the main model serves
             now) covers the preset (preset.size_mb, the rule the coexistence
             check used): 'gpu'.
          2. Short: room is made through the lifecycle,
             ModelLifecycleManager.request_swap('llm'), one eviction at a time
             while the room is short, an eviction made room and a candidate is
             left.  Its own order and rules: the most evictable first, idle
             longest first, never pinned, never a language model (the 0.8B
             stays), never a row in the middle of an inference.  The evicted
             rows go on its swap queue for restoration.
          3. Still short: the same model one step down the run-mode ladder
             (vram_manager.suggest_offload_mode below 'gpu': the projector to
             the CPU, else the CPU); the lifecycle's wake moves it back up
             when room frees.

        Never another model.  Returns (mode, evicted): ``mode`` None when there
        is no VRAM manager, or its ladder cannot be asked (the run mode is then
        decided as before); ``evicted``, the names of the rows evicted for it,
        which auto_setup tells the person of, or gives back (rv_323n F3)."""
        evicted = []
        vm = self._get_vram_manager()
        if vm is None:
            return None, evicted

        def room_mb():
            return int(main_llm_room_gb(vm, serving) * 1024)

        room = room_mb()
        if preset.size_mb <= room:
            return 'gpu', evicted
        try:
            from integrations.service_tools.model_lifecycle import get_model_lifecycle_manager
            lifecycle = get_model_lifecycle_manager()
        except Exception as e:
            logger.info(f"No room made for {preset.display_name}: the model lifecycle "
                        f"could not be reached ({e})")
            lifecycle = None
        while lifecycle is not None and preset.size_mb > room:
            if not lifecycle.request_swap('llm', 'gpu'):
                break
            # request_swap queues the row it evicted, last, for its restoration.
            evicted += [e.get('name') for e in list(getattr(lifecycle, '_swap_queue', ()))[-1:]
                        if e.get('evicted_for') == 'llm']
            try:
                vm.refresh_gpu_info(force=True)
            except Exception:
                logger.debug("GPU reading not refreshed after an eviction", exc_info=True)
            before, room = room, room_mb()
            if room <= before:
                logger.info(f"An eviction freed no room on the card for "
                            f"{preset.display_name}; nothing more is evicted for it")
                break
        if preset.size_mb <= room:
            logger.info(f"Room made for {preset.display_name}: {room} MiB for its "
                        f"{preset.size_mb} MiB")
            return 'gpu', evicted
        try:
            from integrations.service_tools.vram_manager import LLM_BUDGET_KEY
            mode = vm.suggest_offload_mode(LLM_BUDGET_KEY, need='async', running=serving,
                                           below='gpu')
        except Exception as e:
            logger.info(f"The run-mode ladder could not be asked for "
                        f"{preset.display_name} ({e}); its mode is decided as before")
            return None, evicted
        logger.info(f"{preset.display_name} needs {preset.size_mb} MiB and has {room} MiB "
                    f"on the card: it starts in run mode {mode!r}, never as another model")
        return mode, evicted

    def _download_mmproj_only(self, preset: ModelPreset) -> bool:
        """Download just the vision projector (mmproj) for a model.

        Uses the same URL resolution as ``llama_installer.py:download_model``
        (lines 991-1009) — the HF repo filename is ``preset.mmproj_source_file``
        (e.g. ``mmproj-F16.gguf``), NOT ``preset.mmproj_file`` (which is the
        model-specific LOCAL name like ``mmproj-Qwen3.5-0.8B-F16.gguf``).

        The previous implementation was a parallel download path that used
        ``preset.mmproj_file`` for the HF URL, which didn't exist on HuggingFace
        (404), and also doubled the local name via a base-name injection
        (``mmproj-Qwen3.5-0.8B-Qwen3.5-0.8B-F16.gguf``). That was the root
        cause of T9 — the draft 0.8B started without vision because its mmproj
        always failed to download.
        """
        if not preset.has_vision or not preset.mmproj_file:
            return True
        try:
            mmproj_path = self.installer.models_dir / preset.mmproj_file
            if mmproj_path.exists():
                return True
            # Also check if the installer can find it via its search paths
            found = self.installer.get_mmproj_path(preset)
            if found:
                return True
            # Download from HF — use mmproj_source_file (the actual HF filename)
            # just like llama_installer.py:download_model does at line 997.
            hf_name = preset.mmproj_source_file or preset.mmproj_file
            mmproj_url = f"https://huggingface.co/{preset.repo_id}/resolve/main/{hf_name}"
            logger.info(f"Downloading mmproj: {hf_name} -> {preset.mmproj_file}")
            self.installer.download_file_with_progress(mmproj_url, mmproj_path)
            return mmproj_path.exists()
        except Exception as e:
            logger.error(f"mmproj download failed: {e}")
            return False

    def is_llm_available(self) -> bool:
        """Check if any LLM endpoint is ready for completions.

        Delegates to `core.verified_llm.is_llm_inference_verified` which
        issues a real /v1/chat/completions probe and asserts non-empty
        content. This replaces the older /v1/models shallow check —
        /v1/models can report a loaded catalog entry even when inference
        is broken.

        Symptom class: shallow-signal health check (see HARTOS Stage-A
        Symptom #4 from 2026-04-16 master-orchestrator run).
        """
        if self.is_cloud_configured():
            return True
        try:
            from core.verified_llm import is_llm_inference_verified
        except ImportError:
            # Fallback to the legacy /v1/models probe if HARTOS core
            # isn't importable (shouldn't happen in bundled mode but
            # defense-in-depth for dev-tree edge cases).
            return self._is_llm_available_legacy()
        port = self.config.get('server_port', 8080)
        return is_llm_inference_verified(
            url=f'http://127.0.0.1:{port}',
            timeout=5.0,
        )

    def _is_llm_available_legacy(self) -> bool:
        """Legacy shallow-signal probe (kept only for HARTOS-missing edge case)."""
        try:
            import json as _json
            import urllib.request
            port = self.config.get('server_port', 8080)
            req = urllib.request.Request(
                f'http://127.0.0.1:{port}/v1/models',
                method='GET'
            )
            with urllib.request.urlopen(req, timeout=2) as resp:
                if resp.status != 200:
                    return False
                data = _json.loads(resp.read())
                return bool(data.get('data'))
        except Exception:
            return False

    def is_llm_server_running(self) -> bool:
        """Check if a llama-server process is reachable — even if still loading a model.

        Unlike is_llm_available() (which requires 200 = healthy), this returns True
        for ANY HTTP response (200, 500, 503). Only returns False when the connection
        is refused (no process listening). Used by startup logic to avoid launching
        a duplicate server while a model is still loading.
        """
        if self.is_cloud_configured():
            return True
        import urllib.request
        port = self.config.get('server_port', 8080)
        try:
            req = urllib.request.Request(f'http://127.0.0.1:{port}/health', method='GET')
            with urllib.request.urlopen(req, timeout=2):
                return True  # 200 = healthy
        except urllib.request.HTTPError:
            return True  # 500/503 = server exists, model loading
        except Exception:
            return False  # ConnectionRefused/Timeout = no server

    def detect_and_cache_version(self) -> int | None:
        """Detect the installed llama.cpp build number and cache it in config."""
        version = self.installer.get_version()
        if version is not None:
            self.config["llama_cpp_build"] = version
            self._save_config()
            logger.info(f"Detected llama.cpp build: b{version}")
        return version

    def get_cached_version(self) -> int | None:
        """Get the cached llama.cpp build number from config."""
        return self.config.get("llama_cpp_build")

    def is_port_available(self, port: int) -> bool:
        """
        Check if a port is available for use

        Args:
            port: Port number to check

        Returns:
            True if port is available, False if occupied
        """
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(1)
                s.bind(('127.0.0.1', port))
                return True
        except Exception:
            return False

    def find_available_port(self, start_port: int = 8080, max_attempts: int = 10) -> int | None:
        """
        Find an available port starting from start_port

        Args:
            start_port: Port to start searching from
            max_attempts: Maximum number of ports to try

        Returns:
            Available port number or None if none found
        """
        for port in range(start_port, start_port + max_attempts):
            if self.is_port_available(port):
                logger.info(f"Found available port: {port}")
                return port
        return None

    def check_server_type(self, port: int) -> tuple[str, dict | None]:
        """
        Check what type of server is running on the given port

        Args:
            port: Port to check

        Returns:
            Tuple of (server_type, server_info)
            server_type: One of ServerType enum values
            server_info: Dict with server details if applicable
        """
        try:
            # Try health endpoint first (with Nunba identifier)
            health_url = f"http://127.0.0.1:{port}/health"
            response = requests.get(health_url, timeout=2)

            if response.status_code == 200:
                try:
                    health_data = response.json()

                    # Check if this is a Nunba-managed server
                    if health_data.get("managed_by") == "Nunba":
                        logger.info(f"Detected Nunba-managed llama.cpp server on port {port}")
                        return ServerType.NUNBA_MANAGED, health_data

                    # Check if it's llama.cpp (has "status" field)
                    if "status" in health_data:
                        logger.info(f"Detected external llama.cpp server on port {port}")
                        return ServerType.EXTERNAL_LLAMA, health_data

                except Exception:
                    pass
            elif response.status_code == 503:
                # llama-server is alive but the model is mid-load.  Body is
                # ``{"error":{"message":"Loading model","type":"unavailable_error","code":503}}``.
                # Treat this as ALIVE — the server has bound the port and is
                # serving HTTP, it's just warming up.  Returning OTHER_SERVICE
                # here would cause the LLM-WATCHDOG to queue another restart,
                # which extends the loading window, which re-triggers another
                # 503 on the next probe — self-amplifying restart loop seen
                # 2026-05-11 20:15-20:20 (crash_count climbed 2→3→4 entirely
                # from this false-alarm cycle, while llama-server stayed up).
                try:
                    body = response.json()
                    err_msg = ''
                    if isinstance(body, dict):
                        err_msg = (body.get('error') or {}).get('message', '') \
                            if isinstance(body.get('error'), dict) \
                            else str(body.get('error') or '')
                    if 'Loading model' in err_msg or 'loading' in err_msg.lower():
                        logger.info(
                            f"llama-server on port {port} alive but loading "
                            f"model (HTTP 503) — treating as EXTERNAL_LLAMA "
                            f"to suppress restart-amplification.")
                        return ServerType.EXTERNAL_LLAMA, {"status": "loading"}
                except Exception:
                    # Body wasn't JSON, but a 503 from /health on the LLM
                    # port is still much more likely 'warming up' than
                    # 'some other service' — same call: trust port over
                    # status code.
                    logger.info(
                        f"llama-server on port {port} returned 503 with "
                        f"non-JSON body — treating as alive-but-warming.")
                    return ServerType.EXTERNAL_LLAMA, {"status": "loading"}

            # Try /v1/models endpoint (llama.cpp compatibility)
            models_url = f"http://127.0.0.1:{port}/v1/models"
            response = requests.get(models_url, timeout=2)

            if response.status_code == 200:
                try:
                    data = response.json()
                    # llama.cpp returns {"object":"list","data":[...]}
                    if data.get("object") == "list":
                        logger.info(f"Detected external llama.cpp server on port {port} (via /v1/models)")
                        return ServerType.EXTERNAL_LLAMA, {"models": data.get("data", [])}
                except Exception:
                    pass
            elif response.status_code == 503:
                # Same warming-up case via the OpenAI-compat endpoint.
                logger.info(
                    f"llama-server on port {port} /v1/models returned 503 "
                    f"— treating as alive-but-warming.")
                return ServerType.EXTERNAL_LLAMA, {"status": "loading"}

            # Some other service is running
            logger.warning(f"Port {port} is occupied by a non-llama.cpp service")
            return ServerType.OTHER_SERVICE, None

        except Exception as e:
            if _probe_never_connected(e):
                # Nothing listening on this port: port scans probe free ports
                # on purpose, so this stays quiet.
                return ServerType.NOT_RUNNING, None
            # The port took the connection, then the probe failed: it hung
            # (ReadTimeout), or the reply was dropped, reset or not HTTP.  It
            # still reads as NOT_RUNNING, which the LLM watchdog (HARTOS
            # model_lifecycle _check_llm_health) treats as a dead server and
            # restarts, so the reason belongs in the log the installed app
            # keeps.  At DEBUG it was lost: 2026-11-17 10:59:29 the watchdog
            # called 8080 UNREACHABLE between two completions it answered
            # with 200, and no log said why.
            logger.warning(
                f"llama-server probe on port {port} failed "
                f"({type(e).__name__}: {e}) - reading it as NOT_RUNNING")
            return ServerType.NOT_RUNNING, None

    def check_server_running(self, port: int | None = None) -> bool:
        """
        Check if llama.cpp server is running on the specified port

        Args:
            port: Port to check (uses configured port if None)

        Returns:
            True if llama.cpp server is running, False otherwise
        """
        if port is None:
            port = self.config.get("server_port", 8080)

        server_type, _ = self.check_server_type(port)
        return server_type in [ServerType.NUNBA_MANAGED, ServerType.EXTERNAL_LLAMA]

    def _wait_until_serving(self, port: int, timeout: float) -> bool:
        """True once the server on ``port`` has its model LOADED.

        check_server_running counts a 503 "Loading model" as running, on
        purpose (it stops the watchdog restarting a server that is warming
        up). Anything that needs the weights in place -- the residency
        measurement -- must wait past that. Measured 2026-09-24: reading
        free VRAM at "running" booked 0.130 GiB for a dense 2.712 GiB model.
        False when the deadline passes or the server is gone.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            server_type, info = self.check_server_type(port)
            if server_type not in (ServerType.NUNBA_MANAGED,
                                   ServerType.EXTERNAL_LLAMA):
                return False
            if (info or {}).get('status') != 'loading':
                return True
            time.sleep(1.0)
        return False

    def _write_server_status(self, running: bool, pid: int | None = None,
                             model: str | None = None, port: int | None = None):
        """Write server status to SHARED file for cross-app coordination.

        Written to both:
          - ~/.nunba/server_status.json (Nunba-local)
          - ~/.trueflow/server_status.json (TrueFlow reads this)
        Format matches TrueFlow's ServerStatus data class so both apps
        can discover each other's servers.
        """
        # Liveness just changed — drop the cached port probe so the next
        # check_llama_health() re-probes instead of reporting the previous state
        # for up to _LLAMA_PORT_TTL_S.  This is the single chokepoint for both
        # transitions: spawn calls us with True, stop_server with False.
        invalidate_llama_port_cache()

        actual_port = port or self.config.get("server_port", 8080)
        status = {
            "running": running,
            "pid": pid,
            "port": actual_port,
            "model": model,
            "started_by": "Nunba",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "projectPath": None,
            "projectName": "Nunba"
        }
        # Write to all known status file locations
        for status_path in [
            self.server_status_file,  # ~/.nunba/server_status.json
            home_dir() / ".trueflow" / "server_status.json",
        ]:
            try:
                status_path.parent.mkdir(parents=True, exist_ok=True)
                with open(status_path, 'w') as f:
                    json.dump(status, f, indent=2)
            except Exception as e:
                logger.debug(f"Failed to write status to {status_path}: {e}")

    def start_server(self, model_preset: ModelPreset | None = None, force_new_port: bool = False) -> bool:
        """Start the llama.cpp server (_start_server_once), saying to the
        VRAM manager that a start is under way for as long as it is: every
        way out of the start, the wait on another starter included, closes
        what was said."""
        said = self.say_where_the_chat_model_goes()
        started = False
        try:
            started = bool(self._start_server_once(model_preset, force_new_port))
            return started
        finally:
            if said:
                self._chat_model_start_ended(started, said)

    def _wait_for_start_under_way(self, done=None) -> str:
        """Wait out a start another starter has under way: the one lock
        protocol of _start_server_once and _main_serving_now.

        A start under way holds the start lock (_SERVER_START_LOCK) until its
        server answers or its start fails.  A lock under 120 s old is waited
        on, in 0.5 s steps for up to 60 s; an older one is stale and removed.
        Returns 'none' (no start under way, or a stale lock removed),
        'served' (``done()`` said true while waiting), 'ended' (the lock
        went) or 'timed_out'.  An error while reading or waiting is logged
        and read as 'none'."""
        lock_file = self.config_dir / _SERVER_START_LOCK
        try:
            if not lock_file.exists():
                return 'none'
            lock_age = time.time() - lock_file.stat().st_mtime
            if lock_age >= 120:
                logger.warning(f"Stale server lock ({lock_age:.0f}s old) — removing")
                lock_file.unlink(missing_ok=True)
                return 'none'
            logger.info(f"Server start already in progress (lock age: {lock_age:.0f}s) — waiting...")
            for _ in range(120):
                time.sleep(0.5)
                if not lock_file.exists():
                    return 'ended'
                if done is not None and done():
                    return 'served'
            return 'timed_out'
        except Exception:
            logger.warning("Server start lock not read; going on as if no start were under way",
                           exc_info=True)
            return 'none'

    def _main_serving_now(self, serve, kept: dict) -> bool:
        """Whether the main LLM serves on its own port now, as ours and
        serving ``serve``: its ledger row is then its room (main_llm_room_gb).

        The one read of the main port for auto_setup, at step 0 and again
        where it sizes the room (#349):
          * a start under way is waited out first (_wait_for_start_under_way):
            its port answers only when it ends;
          * a server still loading its model (503 "Loading model") is the
            model this machine already runs: waited for up to
            MODEL_LOAD_WAIT_S, else failed, and a failed server holds no room
            (review of c1e181b5, F1).  Live 27 Nov 2026 11:55 IST (D20): a
            scan during the 4B's load saved the 2B as the choice while the
            4B kept serving;
          * a server that answers is judged by _keep_main_server (#323):
            another program's memory is not ours to count, and our own start
            of another model is stopped before the room is measured.
        ``kept`` holds each port's latest verdict for this setup run.  Each
        read judges the server that answers now: a server stopped earlier in
        the run has left the port, so whatever answers there is a new process
        (our own start of ``serve``, say), and one that has not come back
        reads False above (rv_349 F1)."""
        port = self.config.get('server_port')
        if not port:
            return False
        self._wait_for_start_under_way()
        main_type, main_info = self.check_server_type(port)
        serving = main_type in (ServerType.NUNBA_MANAGED, ServerType.EXTERNAL_LLAMA)
        if serving and (main_info or {}).get('status') == 'loading':
            logger.info(f"Auto-setup: the LLM on :{port} is still loading its model; "
                        f"waiting up to {MODEL_LOAD_WAIT_S}s before choosing anything")
            if not self._wait_until_serving(port, timeout=MODEL_LOAD_WAIT_S):
                logger.warning(f"Auto-setup: the LLM on :{port} did not finish loading "
                               f"in {MODEL_LOAD_WAIT_S}s; treating it as failed")
                serving = False
        if not serving:
            return False
        kept[int(port)] = self._keep_main_server(int(port), serve)
        return kept[int(port)] == 'ours'

    def _start_server_once(self, model_preset: ModelPreset | None = None, force_new_port: bool = False) -> bool:
        """
        Start the llama.cpp server with automatic port conflict resolution

        Args:
            model_preset: Model to load (uses selected model if None)
            force_new_port: Force finding a new port even if configured port is available

        Returns:
            True if server started successfully, False otherwise
        """
        # Prevent double start across processes/threads using a file lock.
        # Each code path (--setup-ai, app.py warm-up, /chat fallback) creates
        # its own LlamaConfig instance, so in-memory flags don't work.
        lock_file = self.config_dir / _SERVER_START_LOCK

        # Looking for the lock and taking it are one step (an exclusive
        # create): two starters that looked together both found no lock and
        # both started (live 2026-12-12 09:34 IST, two 4B servers in the same
        # millisecond).  The starter that loses the create waits the winner
        # out like any later starter.
        held = False
        for _ in range(3):
            # Another process already starting: wait it out (one lock
            # protocol, _wait_for_start_under_way); its server serving is reused.
            waited = self._wait_for_start_under_way(done=self.is_llm_available)
            if waited == 'served':
                logger.info("Server started by another process — reusing")
                return True
            if waited in ('ended', 'timed_out'):
                try:
                    if self.is_llm_available():
                        return True
                    logger.warning("Server start by another process timed out")
                    return False
                except Exception:
                    logger.warning("The server another process started could not be checked; "
                                   "starting our own", exc_info=True)
            try:
                with open(lock_file, 'x') as f:
                    # Ours from the moment it exists: a write that fails
                    # after the create must not leave the file behind for
                    # the next starter to wait out.
                    held = True
                    f.write(str(os.getpid()))
                break
            except FileExistsError:
                continue
            except Exception:
                logger.warning("Server start lock not written; starting without it",
                               exc_info=True)
                break
        else:
            logger.warning("Server start lock was taken at every try; starting without it")

        try:
            return self._do_start_server(model_preset, force_new_port)
        finally:
            # The lock is its holder's until the start ends.
            if held:
                try:
                    lock_file.unlink(missing_ok=True)
                except OSError:
                    logger.debug("Server start lock not removed", exc_info=True)

    def _derive_ctx_size(self, model_preset, model_path=None, experts_in_ram=False):
        """Context size for a llama-server spawn, derived from the box.

        ONE authority for every spawn site.  The caption/draft server used to
        hardcode 2048 while the main server derived its size here, so the two
        servers disagreed about how much context the same class of prompt
        needs — and 2048 was too small for the draft-first dispatcher and the
        recipe pipeline that share :8081 (measured overflows at 2066, 3223
        and 4386 tokens, all reporting n_ctx 2048).

        ``model_path``: the resolved .gguf, when the caller has it.  Both
        spawn sites do.  It lets the weights be MEASURED rather than taken
        from ``preset.size_mb``, whose unit is not consistent across the
        preset table — see ``llama_installer.model_size_gib``.

        WHAT IS OWNED HERE vs IN HARTOS (2026-09-22 unification).  This method
        owns the MEASURING — forcing a fresh VRAM probe, sizing the weights off
        the file, writing the decision log.  The DECISION — which tier a given
        headroom earns, and the cap — moved to
        ``core.llama_geometry.derive_ctx_size`` so the HARTOS-side spawners
        (``model_lifecycle``'s standalone fallback, ``llamacpp_manager``'s
        onboarding path) consult the same table instead of each carrying its
        own ladder.  HARTOS cannot import Nunba, so shared policy can only live
        downstream; the tier rule is model-agnostic arithmetic on two GiB
        readings, so nothing Nunba-specific went with it.

        ``experts_in_ram``: this start puts a mixture of experts' experts in
        system RAM (HARTOS model_catalog.experts_in_ram of its placement).  The
        headroom is then measured against what the GPU holds -- the file's
        non-expert bytes (model_catalog.non_expert_bytes) -- not the whole
        file: a 19 GiB MoE on a card with 5 GiB free read as negative headroom
        and got 4096, under the ~8K tool schema (owner's Qwen4 ask, 12-04).
        """
        # Context size is VRAM-aware for every declared runtime family.
        if _runtime_family(model_preset):
            # The tier table itself (≥3 GiB remaining → 16384, ≥2 → 8192,
            # else 4096, capped) is core.llama_geometry.CTX_TIERS — see the
            # ownership note in this method's docstring.  What stays here is
            # the measurement the table is fed.
            try:
                from core.llama_geometry import derive_ctx_size, describe_tiers
                from integrations.service_tools.vram_manager import vram_manager
                # force=True: detect_gpu() is a plain memo with no TTL of its
                # own, and refresh_gpu_info()'s bundled TTL is 120 s -- a spawn
                # is exactly the moment a cached VRAM reading is worthless,
                # because the server we are replacing may still be holding its
                # weights when the sample was taken.  MEASURED 2026-09-10:
                #   16:19:58,967  nvidia-smi: 8.0 GB total, 2.98 GB free
                #   16:20:16      llama-server on :8080 died
                #   16:21:55,203  Dynamic context size: 4096 (free=3.0GB ...)
                #   16:21:59,261  nvidia-smi: 8.0 GB total, 7.56 GB free
                # The decision read a 117-second-old sample (inside the TTL,
                # so an unforced refresh would have returned it too), saw
                # 0.1 GB of headroom where there was 4.76, and pinned n_ctx at
                # 4096 for the whole process -- under the 8026-token tool
                # schema, so every create/reuse turn 400'd and agent
                # 28160128202 produced 0 action files in 3 CREATE turns.
                free_gb = vram_manager.refresh_gpu_info(
                    force=True).get('free_gb', 0)
                # macOS only, and only for THIS sizing decision: a Mac has no
                # nvidia-smi/rocm-smi, and vram_manager latches the all-zero
                # reading for such hosts before its Metal branch runs, so
                # free_gb is 0.0 on every Mac and ctx pins at the 4096 tier,
                # below the ~8k-token tool schema (every agentic turn 400s).
                # Measured 2026-11-17 on an M4 16 GB:
                #   Dynamic context size: 4096 (VRAM free=0.000GiB ...)
                #   llama 400: request (4288 tokens) exceeds ... (4096 tokens)
                # Metal shares unified memory, so available RAM is the headroom.
                # Stopgap (TODO(remove), see _darwin_unified_free_gib): the
                # real fix is in HARTOS vram_manager.  Applies only when the
                # probe gave nothing, so the fixed probe wins as soon as it
                # ships, and every other platform is untouched.
                if not free_gb and sys.platform == 'darwin':
                    free_gb = _darwin_unified_free_gib()
                # MEASURE the weights.  `preset.size_mb / 1024.0` mixed units:
                # size_mb is decimal MB on the rows whose files were measured
                # (2B, 4B), so dividing by the binary 1024 overstated the 4B
                # by 133 MB against a free_gb that really is GiB.  Live
                # 2026-09-22 08:15:49 that was the whole decision:
                #   free 4.84 - 2910/1024  = 1.998203 -> `>= 2.0` FALSE -> 4096
                #   free 4.84 - true 2.7121 = 2.127886 -> `>= 2.0` TRUE  -> 8192
                # and 4096 cannot hold the measured 8026-token tool schema, so
                # every agentic turn 400'd for the life of the process.
                model_gb = model_size_gib(
                    model_preset, model_path=model_path,
                    installer=getattr(self, 'installer', None))
                held = None
                if experts_in_ram and model_path:
                    from integrations.service_tools.model_catalog import (
                        non_expert_bytes,
                    )
                    held = non_expert_bytes(str(model_path))
                    if held:
                        model_gb = held / BYTES_PER_GIB
                remaining = free_gb - model_gb  # VRAM after model loads
                # Compared EXACTLY, no tolerance (owner 2026-09-22): the unit
                # fix above is the whole fix, and a margin here would be a
                # second mechanism for one decision -- the kind that lets
                # the first one silently rot.  The comparison now happens once,
                # in core.llama_geometry, for every spawner in both repos.
                ctx_size = derive_ctx_size(free_gb, model_gb)
                # Precision is not cosmetic here.  The `.1f` this replaces
                # printed remaining=1.998203 as "remaining=2.0GB" next to a
                # `>= 2.0` test, so the log showed a number that SATISFIES the
                # condition beside the branch that rejected it — every prior
                # investigation read the line as a pass.  Print the raw inputs
                # at a precision the comparison actually uses, name the
                # threshold, and say where the model size came from.
                # Never let building the LOG LINE change the DECISION: this
                # whole block is inside an `except Exception -> ctx_size =
                # 8192`, so an unguarded stat here could discard a correctly
                # computed 12288 if the file moved between the two calls.
                try:
                    _basis = (f"{held}B of non-expert weights on the GPU, its "
                              f"experts in RAM" if held
                              else f"{os.path.getsize(str(model_path))}B measured"
                              if model_path and os.path.exists(str(model_path))
                              else f"size_mb="
                                   f"{getattr(model_preset, 'size_mb', 0)} estimate")
                except OSError:
                    _basis = "size unavailable"
                # The thresholds are rendered FROM the table, not retyped, so
                # the log can never advertise a gate the code does not use.
                logger.info(
                    f"Dynamic context size: {ctx_size} "
                    f"(VRAM free={free_gb:.3f}GiB, model={model_gb:.3f}GiB "
                    f"[{_basis}], remaining={remaining:.3f}GiB, "
                    f"tiers {describe_tiers()} GiB)")
            except Exception:
                # Unmeasurable box (no GPU probe, or no HARTOS at all) ->
                # core.llama_geometry.CTX_FALLBACK, the SAME mid-table default
                # every other spawner falls back to.  ctx_for_role('main')
                # with nothing to measure IS that default; asking for it keeps
                # this branch from becoming a fourth place the number is
                # written.  The bare literal survives only for a standalone
                # Nunba checkout with no HARTOS on the path — there is no
                # shared vocabulary to read in that case, by definition.
                try:
                    from core.llama_geometry import ctx_for_role
                    ctx_size = ctx_for_role('main')
                except ImportError:
                    ctx_size = 8192
        else:
            ctx_size = self.config.get("context_size", 8192)

        # Cap context: 12K balances quality + VRAM for F5-TTS coexistence.
        # KV cache cost: ~1GB per 8K for 4B, ~0.5GB per 8K for 2B.
        # Raised from 10240→12288 (2026-05-15) after context-overflow
        # diagnosis (langchain.log 32× "Context size has been exceeded"
        # per session).  Companion fixes already in place: HARTOS
        # MessageTokenLimiter max_tokens=3500 (was 4000) + chat_instructor
        # added to context_handling.add_to_agent in 5 sites.  This +2K
        # ctx provides extra headroom for tool schemas (~3-5K tokens)
        # plus system prompt (~1.5K) on top of trimmed history.
        # Net KV cost at 12K: ~1.5GB for 4B Q4 — still leaves ~2GB for
        # F5-TTS / Indic Parler coexistence on the 8GB-VRAM laptop tier.
        #
        # The number itself is core.constants.LLAMA_CTX_SIZE_DEFAULT, read
        # through core.llama_geometry.ctx_cap().  It was a literal 12288 here
        # AND a literal 12288 in constants.py AND in hart-llm.nix AND in
        # hart-llm.service — four declarations of one ceiling, three of which
        # already have a guard pinning them together
        # (HARTOS tests/unit/test_source_guard_llama_ctx_size_agrees.py).
        # This was the fourth, and it was the one nothing checked.
        #
        # Without HARTOS on the path there is no cap to apply — and there is
        # also no vram_manager, so the tiers above never ran and ctx_size is
        # whatever the operator's own llama_config.json says.  Capping a
        # hand-written value against a number we cannot read would mean
        # re-stating 12288 here, which is the duplication being removed.
        try:
            from core.llama_geometry import ctx_cap
        except ImportError:
            return ctx_size
        return min(ctx_size, ctx_cap())

    def _do_start_server(self, model_preset=None, force_new_port=False):
        """Internal server start — called by start_server() with lock protection."""
        _caption_port = self._caption_server_port()
        # #124/#134 — apply any queued llama.cpp binary upgrade BEFORE (re)start,
        # but ONLY when NO local llama-server is holding the (shared) binary.
        # Gate on check_server_running() (a real llama-server on the port), NOT
        # is_llm_available() — the latter returns True when a cloud API is
        # configured, which would skip the LOCAL binary swap forever.
        # Check EVERY managed port: the main server AND the caption server
        # run from the same binary dir, so a swap while either is up
        # would fail the move-aside (Windows locks the running .exe).
        try:
            _main_port = self.config.get("server_port", 8080)
            _busy = (self.check_server_running(_main_port)
                     or self.check_server_running(_caption_port))
            if self.config.get('pending_llama_swap') and not _busy:
                self.apply_pending_llama_upgrade()
        except Exception as _upg_err:
            logger.warning(f"[llama-upgrade] pending-apply check failed: {_upg_err}")
        # Get desired port
        desired_port = self.config.get("server_port", 8080)

        # The model this start serves: the one asked for, else the choice
        # (selected_model_index).  Its weights missing, a model on disk answers
        # for this run only and the choice stays (_model_to_serve).  Read
        # before the port scan, which keeps a server only when it serves this
        # model (#323).  Model selection is the orchestrator's job
        # (ModelCatalog.select_best + VRAMManager); this only resolves it.
        if not model_preset:
            idx = self.config.get('selected_model_index', 0)
            if 0 <= idx < len(MODEL_PRESETS):
                model_preset = MODEL_PRESETS[idx]
            else:
                model_preset = MODEL_PRESETS[0]
        chosen_preset = model_preset
        model_preset, model_path, stand_in = self._model_to_serve(model_preset)

        # Check desired port AND common llama.cpp ports for existing servers
        # (_main_port_candidates), so a second server is not started beside
        # our own.  Never the caption server's port, not even as the desired
        # port: what listens there is Nunba's 0.8B caption model, not a main
        # LLM.  Live 2026-09-13 the main server on :8080 crashed at 12:23; the
        # watchdog's restart came through here, found the caption server on
        # :8081, wrote server_port=8081 and returned True
        # ("Nunba LLM restart SUCCEEDED on port 8081") with :8080 left empty.
        #
        # A server found there is kept only by the one rule for it
        # (_keep_main_server, #323): Nunba's own start serving this model.
        # Our own start of another model is stopped first.  Another program's
        # server is left running and its port is not taken (force_new_port);
        # the person is told once ours serves.
        _check_ports = self._main_port_candidates()
        _foreign_ports = []

        for _port in _check_ports:
            server_type, server_info = self.check_server_type(_port)

            if server_type in (ServerType.NUNBA_MANAGED, ServerType.EXTERNAL_LLAMA):
                _kept = self._keep_main_server(_port, model_preset)
                if _kept == 'foreign':
                    _foreign_ports.append(_port)
                    force_new_port = force_new_port or _port == desired_port
                    continue
                if _kept == 'stopped':
                    continue
                logger.info(f"Nunba's own llama-server already serves "
                            f"{model_preset.display_name} on port {_port}")
                self.api_base = f"http://127.0.0.1:{_port}/v1"
                self._propagate_llm_url(self.api_base)
                if self.config.get("server_port") != _port:
                    self.config["server_port"] = _port
                    self._save_config()

                # Sync orchestrator catalog with the ACTUAL running model.
                # Query /v1/models to get the GGUF filename, then match against
                # MODEL_PRESETS (which map display_name ↔ file_name) and catalog.
                try:
                    import requests as _req
                    resp = _req.get(f"http://127.0.0.1:{_port}/v1/models", timeout=3)
                    if resp.status_code == 200:
                        rj = resp.json()
                        actual_gguf = (rj.get('data', [{}])[0].get('id', '')
                                       or rj.get('models', [{}])[0].get('name', ''))
                        logger.info(f"Running model: {actual_gguf}")

                        # Match GGUF filename to MODEL_PRESETS display name
                        # MODEL_PRESETS is already imported at module level (line 18)
                        # llama-server names the model by the path it was
                        # started with ('C:\\...\\Qwen3.5-4B-UD-Q4_K_XL.gguf',
                        # live 11-17), so compare its file name: comparing
                        # the path never matched, the running 4B read as
                        # unknown and Auto Setup saved the 2B as the choice.
                        # ntpath splits on both separators.
                        served_file = ntpath.basename(actual_gguf)
                        display_name = actual_gguf  # fallback
                        reused_preset = None
                        try:
                            for p in MODEL_PRESETS:
                                if p.file_name == served_file:
                                    display_name = p.display_name
                                    reused_preset = p
                                    # Never written as the choice: a server
                                    # is kept only when it already serves
                                    # the model this start serves
                                    # (_keep_main_server, #323).
                                    break
                        except ImportError:
                            pass

                        # Notify orchestrator so catalog marks it as loaded.
                        # device was the literal 'gpu'.  This is the "server
                        # already running" early return, which never learned how
                        # that server was launched -- and the same file has a
                        # real CPU-only path (:2690-2693) that sets
                        # config["use_gpu"]=False when the installed binary has
                        # no GPU support.  device feeds BOTH mark_loaded() (what
                        # the admin UI shows) and _register_vram(), so a
                        # CPU-resident model was also booked against VRAM.
                        #
                        # is_installed() must run FIRST: binary_supports_gpu is
                        # initialised False at llama_installer.py:206 and is only
                        # assigned by the probe (_binary_has_gpu_support, :427).
                        # Measured on this box, same process: reading the
                        # attribute cold gives False even on a GPU build;
                        # after is_installed() it gives True.  Reading it cold
                        # would mislabel GPU as CPU -- the inverse bug.
                        # Conditions mirror can_use_gpu at :2013.
                        try:
                            self.installer.is_installed()   # populates the flag
                            _on_gpu = (
                                self.config.get("use_gpu", False) and
                                self.installer.gpu_available != "none" and
                                self.installer.binary_supports_gpu
                            )
                            self._mark_main_model_loaded(display_name, _on_gpu)
                            # Count the reused model's video memory under the
                            # spawn path's key 'llm'.  notify_loaded's own
                            # allocate('llm') has no budget row, so with no
                            # row it books 0.0, which left 5.8 GB of a
                            # running 4B unseen (live 11-17).  A figure this
                            # process measured
                            # for this same file around its spawn is what the
                            # model really takes (a mixture of experts run
                            # with --cpu-moe: 2.87 GiB for a 21.19 GiB file),
                            # so it is kept; the file size is booked only
                            # when nothing was measured for this file.  Only
                            # a known preset: an unknown model's size would
                            # be a guess.
                            if _on_gpu and reused_preset is not None:
                                vm = self._get_vram_manager()
                                if vm and llm_vram_measured_for(vm, served_file):
                                    logger.info(
                                        "VRAM allocation kept: llm = %.3fGiB "
                                        "(reused server, measured when this "
                                        "process started %s)",
                                        vm._allocations['llm'], served_file)
                                elif vm:
                                    _booked = model_size_gib(
                                        reused_preset, model_path=actual_gguf,
                                        installer=self.installer)
                                    book_llm_vram(vm, _booked)
                                    logger.info(
                                        "VRAM allocation registered: llm = "
                                        "%.3fGiB (reused server, from file)",
                                        _booked)
                        except ImportError:
                            pass
                    else:
                        logger.info(
                            f"Reused server on :{_port} answered /v1/models "
                            f"with HTTP {resp.status_code} (still loading?); "
                            f"its model is not synced or booked, the next "
                            f"start that finds this server tries again")
                except Exception as _sync_err:
                    logger.info(
                        f"Reused server on :{_port}: catalog sync and VRAM "
                        f"booking stopped ({_sync_err!r}); the next start "
                        f"that finds this server tries again")

                return True

        # Re-check the desired port — use raw TCP bind test to catch a socket
        # bound to it that the HTTP health check misses (a server too busy to
        # answer /health in 2 s reads as NOT_RUNNING there).
        def _is_port_really_free(port):
            """Try to actually bind to the port: False while another socket
            is bound to it, True past one left in TIME_WAIT.

            The socket option decides both.  SO_REUSEADDR binds past
            TIME_WAIT on every OS, and on Linux and macOS it is refused beside
            a listening socket.  On Windows it is not: it binds beside a live
            listener that set SO_REUSEADDR too, as llama-server's socket does,
            so a port a llama-server was serving on read as free and the start
            spawned a second server on it (task #936, 2026-10-21: five
            llama-servers LISTENING on 127.0.0.1:8081).  Windows' own
            SO_EXCLUSIVEADDRUSE is refused beside any socket bound to the port
            and binds past TIME_WAIT (both measured on Windows 11).
            """
            import socket
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.setsockopt(socket.SOL_SOCKET,
                             getattr(socket, 'SO_EXCLUSIVEADDRUSE', socket.SO_REUSEADDR), 1)
                s.bind(('127.0.0.1', port))
                s.close()
                return True
            except OSError:
                return False

        port_free = _is_port_really_free(desired_port)
        server_type, server_info = self.check_server_type(desired_port)

        # A server_port naming the caption port -- what the adoption above
        # wrote live -- is not bound either: the main server takes the next
        # free port, as it does for any other occupied one.
        if (server_type == ServerType.OTHER_SERVICE or force_new_port or not port_free
                or desired_port == _caption_port):
            if server_type == ServerType.OTHER_SERVICE:
                logger.warning(f"Port {desired_port} is occupied by a non-llama.cpp service")
            elif desired_port == _caption_port:
                logger.warning(f"Port {desired_port} is the caption server's port — finding alternative")
            elif not port_free:
                logger.warning(f"Port {desired_port} is bound by another socket — finding alternative")
            elif desired_port in _foreign_ports:
                logger.warning(f"Port {desired_port} serves another program's llama-server "
                               f"— finding alternative")

            # Find an available port (also uses bind test), never the caption
            # server's: it may not have started yet, and its port is its own.
            new_port = None
            for _try_port in range(desired_port + 1, desired_port + 20):
                if _try_port != _caption_port and _is_port_really_free(_try_port):
                    st, _ = self.check_server_type(_try_port)
                    if st == ServerType.NOT_RUNNING:
                        new_port = _try_port
                        break
            if new_port is None:
                new_port = self.find_available_port(start_port=desired_port + 1)
            if new_port is None:
                logger.error("Could not find an available port for llama.cpp server")
                return False

            logger.info(f"Using alternative port: {new_port}")
            # Update config with new port
            self.config["server_port"] = new_port
            self._save_config()
            self.api_base = f"http://127.0.0.1:{new_port}/v1"
            desired_port = new_port

        # Check if we have our own server process running
        if self.server_process and self.server_process.poll() is None:
            logger.info("Server process is already running")
            return True

        # Detect backend: zinc for AMD RDNA GPUs, llama.cpp for everything else
        _use_zinc = self.installer.gpu_available == 'zinc'
        if _use_zinc:
            try:
                from llama.zinc_installer import ZincInstaller
                _zinc = ZincInstaller()
                llama_server = _zinc.find_zinc_server()
                if not llama_server:
                    # Try to build zinc — push progress to SetupProgressCard
                    logger.info("Zinc not installed — building for AMD GPU...")
                    def _zinc_progress(downloaded, total, msg):
                        logger.info(f"Zinc: {msg}")
                        publish_setup_progress({
                            'job_type': 'zinc_amd',
                            'status': 'loading',
                            'message': msg,
                            'model_name': 'Zinc (AMD Vulkan)',
                        })
                    _zinc_ok = _zinc.install(progress_callback=_zinc_progress)
                    # Terminal event — the card completes on
                    # Boolean(data.complete), so without this the AMD/Vulkan
                    # setup card stayed at "loading" for the rest of the
                    # session.  Both outcomes emit; a failed build has to
                    # close its card too.
                    publish_setup_progress({
                        'job_type': 'zinc_amd',
                        'status': 'done' if _zinc_ok else 'error',
                        'complete': True,
                        'model_name': 'Zinc (AMD Vulkan)',
                        'message': ("AMD GPU acceleration ready"
                                    if _zinc_ok else
                                    "AMD GPU acceleration unavailable — using CPU"),
                    })
                    if _zinc_ok:
                        llama_server = _zinc.find_zinc_server()
                if llama_server:
                    logger.info(f"Using zinc (AMD Vulkan): {llama_server}")
                else:
                    logger.warning("Zinc build failed — falling back to llama.cpp")
                    _use_zinc = False
            except ImportError:
                logger.warning("zinc_installer not available — falling back to llama.cpp")
                _use_zinc = False

        if not _use_zinc:
            # Get llama-server path (check system installations first)
            llama_server = self.installer.find_llama_server(check_system_first=True)
            if not llama_server:
                logger.error("llama-server not found. Please install llama.cpp first.")
                return False

            # Log whether using system or Nunba installation
            if self.installer.is_system_installation(llama_server):
                logger.info(f"Using existing system llama.cpp installation: {llama_server}")
            else:
                logger.info(f"Using Nunba-managed llama.cpp installation: {llama_server}")

        # The model and its weights were resolved before the port scan
        # (_model_to_serve); a model on disk standing in for the chosen one is
        # never saved as the choice (#323).
        if not model_path:
            logger.error("No downloaded models found. Please download a model first.")
            return False

        # Check version compatibility for the selected model.
        #
        # The min_build floor is a RECOMMENDED build, not an absolute load
        # requirement: it exists to gate optional build-dependent features
        # like MTP / spec-ngram speculative decoding (added in HEVOLVE_LLAMA_
        # NGRAM_SPEC opt-in path below — verified b9180+ needed for
        # --spec-type ngram-* and --spec-ngram-* flags).  The model itself
        # still loads on lower builds; performance is only degraded for the
        # opt-in features.  Don't hard-block chat here — warn, suppress the
        # build-gated flags via self._suppress_build_gated_features so the
        # command-builder skips them, and proceed.  Auto-setup already
        # surfaced the upgrade path in diagnose() and tried try_download_
        # prebuilt(); if that failed we still get a working chat instead
        # of a dead one.
        self._suppress_build_gated_features = False
        if model_preset.min_build is not None:
            if not _use_zinc:
                # The binary was resolved BEFORE the preset was known (first-
                # existing wins, so a stale system/trueflow copy shadows a
                # freshly-upgraded Nunba-managed one). Now that we know the
                # model's min_build, re-resolve version-aware and switch if a
                # satisfying binary exists — this is what makes the #124
                # upgrade actually take effect instead of downloading an
                # unused copy.
                _best = self.installer.find_llama_server(
                    check_system_first=True, min_build=model_preset.min_build)
                if _best and _best != llama_server:
                    logger.info(
                        f"Switching llama-server for {model_preset.display_name}: "
                        f"{_best} (meets b{model_preset.min_build}+) over "
                        f"{llama_server}")
                    llama_server = _best
            is_ok, cur_ver, req_ver = self.installer.check_version_for_model(
                model_preset, llama_server
            )
            if not is_ok:
                logger.warning(
                    f"FALLBACK: llama.cpp build b{cur_ver} below recommended "
                    f"b{req_ver}+ for {model_preset.display_name}. Proceeding "
                    f"with installed binary; build-gated features (MTP / "
                    f"spec-ngram) will be suppressed for this session. "
                    f"Chat stays available (non-optimized). Auto-setup will "
                    f"retry upgrade on next launch when network is reachable."
                )
                self._suppress_build_gated_features = True

        # Resolution is final here (version-aware switching, if any, is done).
        # Record it as the one authority for "which binary is serving" so
        # diagnostics, the upgrade queue and update_llama_cpp all read the
        # same binary instead of each re-resolving first-existing and landing
        # on a different copy.  Reporting only — never gates an upgrade.
        self.installer.note_serving_binary(llama_server)

        # Where this start puts the model, decided BEFORE its context size and
        # its MTP: both depend on whether a mixture of experts' experts go to
        # system RAM (owner 12-04: MTP is off then, and the context is sized
        # from what the GPU holds).  The flags are still written at the end of
        # the command, where they always were.
        if _use_zinc:
            can_use_gpu = True  # zinc is GPU-only (Vulkan)
            run_mode = 'gpu'
            mmproj_path = engram_path = None
            placement = []
        else:
            # Auto-enable use_gpu when binary and hardware both support it
            if (self.installer.binary_supports_gpu and
                    self.installer.gpu_available != "none" and
                    not self.config.get("use_gpu", False)):
                logger.info("Auto-enabling GPU: binary supports it and GPU is available")
                self.config["use_gpu"] = True
                self._save_config()

            can_use_gpu = (
                self.config.get("use_gpu", False) and
                self.installer.gpu_available != "none" and
                self.installer.binary_supports_gpu
            )

            # The chat model's run mode (projector_offload.md D3): the mode a
            # mover said, where this machine can run it on the GPU.  From here
            # can_use_gpu means "the weights are on the GPU in this start".
            run_mode = self._chat_run_mode(can_use_gpu)
            can_use_gpu = run_mode in CHAT_MODES_ON_GPU

            mmproj_path = (self.installer.get_mmproj_path(model_preset)
                           if model_preset.has_vision else None)
            # The engram n-gram table, a companion file like the projector.
            engram_path = (self.installer.get_engram_path(model_preset)
                           if getattr(model_preset, 'engram_file', None) else None)

            # -ngl and the projector's place, from the mode: the one builder
            # both spawns call (D2).  Without --cpu-moe placement the catalog
            # would admit a mixture of experts (it is sized for that) and the
            # spawn would try to put every byte on the card.
            placement = self._mode_flags(run_mode, mmproj_path, model_path=model_path)
        try:
            from integrations.service_tools.model_catalog import experts_in_ram
            in_ram = experts_in_ram(placement)
        except ImportError:
            in_ram = False      # no HARTOS: _moe_args put no experts in RAM either

        # Build command — context size comes from the one derivation shared
        # with the caption/draft spawn (see _derive_ctx_size).  model_path is
        # already resolved above, so the weights are measured rather than
        # estimated from the preset literal.
        ctx_size = self._derive_ctx_size(model_preset, model_path=model_path,
                                         experts_in_ram=in_ram)

        # Cap threads to 75% of cores — leave headroom for OS + TTS
        max_threads = max(1, int((os.cpu_count() or 4) * 0.75))

        # ── Parallel slots: cap to avoid unified-KV exhaustion ──
        # llama-server defaults --parallel to "auto" and picked 4 slots on
        # the live box (llama_server_8080.log:8 "n_parallel is set to auto,
        # using n_parallel = 4 and kv_unified = true").  With kv_unified the
        # whole n_ctx (12288) is ONE shared KV pool across ALL slots — it is
        # NOT 12288 per slot.  Chat/agent prompts run ~4.4k tokens each
        # (witnessed task.n_tokens = 4433), so ≥3 concurrent ones (draft +
        # autogen experts + daemon) sum past 12288 and the server logs
        # "failed to find free space in the KV cache" → prompt truncation +
        # GPU thrash (~10 t/s) + HTTP 503 — i.e. the "no LLM response"
        # outage.  Cap parallel so the pool can't be over-subscribed.
        # Default 1 (was 2).  Measured 2026-09-03 22:27:08 on the installed
        # build running --parallel 2 --kv-unified: a background
        # autogen.create call carrying 70 tool schemas ran concurrently with
        # a reuse turn and llama failed BOTH with "Context size has been
        # exceeded" (update_slots: decode() failed on the shared pool) — the
        # user got "I hit an internal snag" while the pipeline's retry did
        # the work after the reply had already gone out.  2 slots also halve
        # the wire-trim budget (12288/2 - max_tokens 2048 - margin 2816 =
        # 1280 tokens), which truncated the reuse system prompt (the recipe)
        # on every call.  With 1 slot each request gets the whole ctx and
        # daemon traffic serializes behind the chat turn (26/26 reuse calls
        # 200 under HEVOLVE_LLAMA_PARALLEL=1 the same day).  Env-tunable via
        # HEVOLVE_LLAMA_PARALLEL; raise only on a box launched with a bigger
        # --ctx-size budget.
        try:
            n_parallel = int(os.environ.get('HEVOLVE_LLAMA_PARALLEL', '')
                             or self.config.get('llama_parallel') or 1)
        except (TypeError, ValueError):
            n_parallel = 1
        n_parallel = max(1, min(n_parallel, 4))

        # Build server command — zinc uses simpler CLI than llama.cpp
        if _use_zinc:
            cmd = [llama_server, '-m', model_path, '-p', str(desired_port)]
            logger.info(f"Zinc command: {' '.join(cmd)}")
        else:
            # Publish the ACTUAL serving geometry for the wire-trim budget.
            # HARTOS core.llm_outbound_logger._get_budget_per_slot() reads
            # these (core/constants.py documents them as "must match the
            # server") but nothing ever wrote them: slots defaulted to 1
            # while this spawn passed --parallel 2, so the trimmer allowed
            # ~12288-token requests against a 6144-token slot and every
            # request in between passed untrimmed and died at the server
            # ("Context size has been exceeded" — 31x measured 2026-08-30
            # 18:11-18:12, source autogen.reuse).
            #
            # Through core.llama_geometry.publish_geometry, which OWNS both
            # variable names.  Spelling them inline here is what let a second
            # name (HEVOLVE_LLM_CTX_SIZE, read by HARTOS model_lifecycle) go
            # unnoticed: with the names written out at each site, nothing could
            # tell you the set of them.  One writer, one place to grep.
            if publish_geometry is not None:
                publish_geometry(ctx_size, n_parallel)
            cmd = [
                llama_server,
                "--model", model_path,
                "--port", str(desired_port),
                "--ctx-size", str(ctx_size),
                "--threads", str(max_threads),
                # Explicit cap (see n_parallel above) — overrides llama.cpp's
                # "auto" (=4) that over-subscribed the shared kv_unified pool.
                "--parallel", str(n_parallel),
                "--host", "127.0.0.1",
                "--jinja",
                "--reasoning-format", "deepseek",
                "--reasoning-budget", "0",
                # ``--log-timestamps`` adds ``[HH:MM:SS.mmm]`` to every
                # log line llama-server emits.  Without it, the server
                # log has no clock — verified 2026-05-12 against the
                # 190 MB llama_server_8082.log which couldn't be
                # correlated with frozen_debug timestamps.  Audited via
                # ``llama-server --help`` — the flag is stable across
                # current llama.cpp builds.  Cheapest possible win for
                # ctx-overflow forensics.
                "--log-timestamps",
                # ``--embeddings`` exposes the native /embedding endpoint so
                # hevolveai can encode against THIS already-resident model
                # instead of loading a SECOND Qwen-VL in-process. That second
                # model is what consumed the 50% VRAM cap, and it also holds
                # accelerate's init_empty_weights patch, which left nn.Module
                # registration patched and fired the C160/C172 meta-poison
                # guards -- killing learn_from_reality outright (3 calls, 3
                # raises, error reduction unchanged).
                #
                # WHY THIS IS SAFE TO RE-ENABLE. The flag was removed in Aug
                # 2026 because Qwen3-VL tripped
                # GGML_ASSERT((n_outputs_prev + n_outputs)*n_embd <= embd_size).
                # That reason is OBSOLETE: current llama.cpp self-mitigates and
                # says so, "setting n_batch = n_ubatch = 512 to avoid assertion
                # failure". Measured 2026-09-01 on the EXACT production config
                # (Qwen3.5-4B-UD-Q4_K_XL + mmproj-Qwen3.5-4B-F16, CPU-only so
                # the card was untouched): loaded clean with ZERO GGML_ASSERT,
                # /embedding returned 4 tokens x 2560 dims PER TOKEN, and
                # generation was unaffected ("The capital of France is" ->
                # " Paris."). Per-token is the point: mean-pooling the sequence
                # is precisely the language barrier hevolveai C252 exists to
                # fix. Contextual senses already separate on this model:
                # river-bank vs money-bank cos 0.400, money-bank vs cash-bank
                # cos 0.767.
                #
                # NOTE: pooling stays "none" (the default) because that is what
                # yields per-token vectors. The OAI /v1/embeddings route
                # rejects pooling none as "not OAI compatible", so consumers
                # must use the native /embedding endpoint.
                #
                # Added after the MTP decision below, through embeddings_args:
                # an MTP spawn cannot carry it (measured 2026-09-24).
            ]

            # ── N-gram speculative decoding (no draft model needed) ──
            # The dual-model speculative path Nunba uses today (Qwen3-4B
            # main on :8082 + Qwen3-0.8B draft on :8081) eats ~700MB of
            # VRAM for the draft.  On tight cards (6GB) that pressure
            # forces TTS / vision evictions during chat.
            #
            # llama.cpp ships an alternative: ``--spec-ngram-*`` does
            # speculative decoding by predicting the next tokens from
            # ngram patterns in the current context — no second model,
            # no extra VRAM.  Gain is smaller than dual-model (~1.3-1.8x
            # vs the dual-model ~2x) but the VRAM cost is zero.
            #
            # Verified 2026-05-23 against the live binary at
            # C:\Users\sathi\.trueflow\llama.cpp\build\bin\Release\
            # llama-server.exe --help: ``--spec-ngram-size-n``,
            # ``--spec-ngram-size-m``, ``--spec-ngram-min-hits`` are all
            # present; the earlier ``--mtp-n`` flag I'd guessed at does
            # NOT exist in this build (Multi-Token Prediction requires
            # both newer llama.cpp + a model GGUF with MTP head
            # tensors — Qwen3.5-4B-UD-Q4_K_XL doesn't ship those).
            #
            # Toggle: ``$env:HEVOLVE_LLAMA_NGRAM_SPEC = "1"`` to enable.
            # Anything truthy enables; uses llama.cpp defaults for N/M.
            # When set alongside the dual-model draft (port 8081), the
            # dual-model takes precedence inside llama-server; clearing
            # ``HEVOLVE_DRAFT_FIRST`` makes ngram the active path.
            _ngram_spec = (os.environ.get('HEVOLVE_LLAMA_NGRAM_SPEC', '')
                           or '').strip().lower()
            if _ngram_spec in ('1', 'true', 'yes', 'on') and not getattr(
                    self, '_suppress_build_gated_features', False):
                # ``--spec-type`` MUST be set to one of the ngram-*
                # variants for the size flags to take effect — without
                # it the binary defaults to ``none`` and silently
                # ignores the rest.  Re-verified 2026-05-23 against
                # the live binary: valid values are
                # ``ngram-cache|ngram-simple|ngram-map-k|ngram-map-k4v|
                # ngram-mod``.  ``ngram-map-k`` is the default-balanced
                # choice for chat workloads.
                #
                # ``_suppress_build_gated_features`` is True when the
                # installed llama.cpp build is below model_preset.min_build
                # (set in the version-check warn-and-proceed path above).
                # The ngram-spec flags need b9180+; skipping them keeps
                # chat available on the older binary while auto-setup
                # retries the upgrade in the background.
                cmd.extend([
                    "--spec-type", "ngram-map-k",
                    "--spec-ngram-size-n", "3",
                    "--spec-ngram-size-m", "4",
                    "--spec-ngram-min-hits", "1",
                ])
            elif _ngram_spec in ('1', 'true', 'yes', 'on'):
                logger.warning(
                    "FALLBACK: HEVOLVE_LLAMA_NGRAM_SPEC requested but "
                    "installed llama.cpp build does not support it; "
                    "starting without speculative-decoding flags."
                )
                logger.info(
                    "[SPEC-NGRAM] Enabling n-gram speculative decoding "
                    "(--spec-type ngram-map-k) — opt-in via "
                    "HEVOLVE_LLAMA_NGRAM_SPEC.  No draft model needed; "
                    "~1.5x first-token speedup on chat patterns with "
                    "no extra VRAM cost."
                )

            # ── Multi-Token Prediction (MTP) ──────────────────────
            # Switched on by the MODEL, not an env flag (owner, 2026-09-24:
            # "automatic from model").  This block used to append
            # --spec-type draft-mtp only when HEVOLVE_LLAMA_MTP_N >= 1,
            # which was set nowhere, so the Tiel-Coder MTP preset loaded as
            # a plain MoE.  model_catalog.mtp_spec_args decides from the
            # GGUF's own MTP head AND from whether THIS binary accepts the
            # flag (an unknown --spec-type makes llama-server exit at start;
            # builds 7909/8200 on this box lack it).  HEVOLVE_LLAMA_MTP_N is
            # still honoured as an override: 0 = off, N = draft depth.  The
            # same call every spawn path makes.  Off while this start's
            # placement puts the experts in system RAM (owner, 12-04).
            _mtp_args = []
            try:
                from integrations.service_tools.model_catalog import mtp_spec_args
                _mtp_args = mtp_spec_args(str(model_path), str(llama_server),
                                          experts_in_ram=in_ram)
                cmd.extend(_mtp_args)
            except Exception as e:
                logger.info("MTP probe skipped (%s); launching without it", e)
            cmd.extend(embeddings_args(_mtp_args))

            # A declared runtime family's sampler flags, from its model card:
            # the one family predicate (_runtime_family) and its table.
            _family = _runtime_family(model_preset)
            if _family:
                cmd.extend(RUNTIME_FAMILY_SAMPLING[_family])

            # Add vision model flags
            if model_preset.has_vision:
                cmd.append("--kv-unified")
                if mmproj_path:
                    cmd.extend(["--mmproj", mmproj_path])

            # The engram n-gram table, next to the projector:
            # model_catalog.engram_args, the one answer every spawn asks.
            try:
                from integrations.service_tools.model_catalog import engram_args
                cmd.extend(engram_args(engram_path, str(llama_server)))
            except Exception as e:
                logger.info("Engram probe skipped (%s); launching without it", e)

            # -ngl and the projector's place, decided above (placement).
            cmd.extend(placement)
            if can_use_gpu:
                if self.installer.gpu_available == "cuda":
                    logger.info("GPU acceleration enabled (CUDA + flash-attn)"
                                + ("; the projector runs on the CPU" if run_mode == 'cpu_projector'
                                   else ""))
                elif self.installer.gpu_available == "metal":
                    logger.info("GPU acceleration enabled (Metal)")
            else:
                if self.config.get("use_gpu", False) and not self.installer.binary_supports_gpu:
                    logger.warning("GPU requested but binary doesn't support it - using CPU")
                logger.info("Using CPU-only mode")

        try:
            logger.info(f"Starting server on port {desired_port}: {' '.join(cmd)}")

            # Start the server process.
            # startupinfo ONLY, deliberately — this spawn previously built its
            # own STARTUPINFO inline and passed no creationflags, and llama-server
            # is a long-lived child on the chat hot path, so this de-duplication
            # must not change its spawn semantics.  Taking only the startupinfo
            # keeps behaviour byte-identical while removing the copy.  (Two of the
            # eleven copies found 2026-08-11 diverged exactly here: some passed
            # CREATE_NO_WINDOW, these did not — which is what duplication does.)
            from desktop.platform_utils import get_subprocess_flags
            startupinfo = get_subprocess_flags().get('startupinfo')

            # Set cwd to binary dir so DLLs (ggml-cuda.dll, mtmd.dll) are found
            bin_dir = str(Path(llama_server).parent)
            # llama_child_env: os.environ.copy() + thinking-off (task #652).
            env = llama_child_env()
            env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
            # Zinc (AMD Vulkan) needs RADV cooperative matrix for RDNA4
            if _use_zinc:
                env["RADV_PERFTEST"] = "coop_matrix"

            # Capture llama-server stdout/stderr to a dedicated log file
            # so diagnostics survive the process death.  Previously stdout
            # was subprocess.PIPE which (a) only got drained during the
            # startup loop, leaving the buffer to fill and BLOCK the
            # server after start_server() returned, (b) lost all
            # post-mortem context on external death (CUDA crash, OOM).
            # See task #80 — the silent-crash investigation that
            # surfaced this gap.
            _llama_log_dir = os.path.join(
                str(home_dir()), 'Documents', 'Nunba', 'logs'
            )
            try:
                os.makedirs(_llama_log_dir, exist_ok=True)
            except Exception:
                _llama_log_dir = bin_dir  # fallback to binary dir
            _llama_log_path = os.path.join(
                _llama_log_dir, f'llama_server_{desired_port}.log'
            )
            # Append-mode preserves history across restarts.  Write a
            # session-start banner so a tail can locate the current run.
            _log_from = 0       # where this start's section of the log begins
            try:
                _rotate_log_if_oversized(_llama_log_path)  # PERF-2: bound at spawn (across restarts)
                if os.path.exists(_llama_log_path):
                    _log_from = os.path.getsize(_llama_log_path)
                _llama_log_fh = open(_llama_log_path, 'ab')
                _banner = (
                    f"\n===== {time.strftime('%Y-%m-%dT%H:%M:%S')} "
                    f"llama-server start port={desired_port} "
                    f"model={model_preset.display_name} =====\n"
                ).encode()
                _llama_log_fh.write(_banner)
                _llama_log_fh.flush()
                logger.info(
                    f"llama-server stdout/stderr → {_llama_log_path}"
                )
            except Exception as _log_err:
                logger.warning(
                    f"Could not open llama-server log file at "
                    f"{_llama_log_path}: {_log_err} — falling back to DEVNULL"
                )
                _llama_log_fh = subprocess.DEVNULL
                _llama_log_path = None

            # Free VRAM the instant BEFORE the spawn.  Paired with the read
            # taken once the server answers /health, the difference is what
            # this model actually costs on this card -- the only way to get
            # it: `nvidia-smi --query-compute-apps=pid,used_memory` returns
            # [N/A] on Windows WDDM, so per-process VRAM is not obtainable
            # from the driver at all.
            _vram_before = None
            try:
                _vm_pre = self._get_vram_manager()
                if _vm_pre and can_use_gpu:
                    _vram_before = fresh_free_vram_gb(_vm_pre)
                    # The same reading is the baseline the room held for this
                    # start counts the load from: what is on the card since is
                    # this server's, not held a second time (#215, HARTOS
                    # llm_reserve_gb).  An older manager without it holds the
                    # whole room, as before.
                    if hasattr(_vm_pre, 'llm_spawn_began'):
                        _vm_pre.llm_spawn_began(_vram_before)
            except Exception as _pre_err:
                logger.debug(f"pre-spawn VRAM read skipped: {_pre_err}")

            self.server_process = subprocess.Popen(
                cmd,
                stdout=_llama_log_fh,
                stderr=subprocess.STDOUT,  # merge into same file
                cwd=bin_dir,
                env=env,
                startupinfo=startupinfo,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            )
            # Close our handle on the file — the subprocess holds its own
            # inherited handle.  Keeping ours open just leaks an FD per
            # restart.  DEVNULL is a sentinel; nothing to close.
            if _llama_log_fh is not subprocess.DEVNULL:
                try:
                    _llama_log_fh.close()
                except Exception:
                    pass

            # Wait for server to be ready.  We no longer drain stdout
            # in-process — the OS routes it to the dedicated log file
            # (above), so the buffer can never fill up and block the
            # server.  Liveness is detected via check_server_running()
            # (HTTP /health).
            timeout_seconds = 120 if model_preset.has_vision else 60
            start_time = time.time()
            logger.info(f"Waiting for server to start (timeout: {timeout_seconds}s)...")

            def _read_log_tail(n_bytes: int = 2000) -> str:
                """Return the last n_bytes of the llama-server log for
                diagnostic output.  Used when the process dies during
                startup so the operator sees WHY without grepping a
                separate file.  Bounded read; non-fatal."""
                if not _llama_log_path:
                    return ''
                try:
                    with open(_llama_log_path, 'rb') as _diag:
                        _diag.seek(0, 2)
                        _size = _diag.tell()
                        _diag.seek(max(0, _size - n_bytes))
                        return _diag.read().decode('utf-8', errors='replace')
                except Exception:
                    return ''

            while time.time() - start_time < timeout_seconds:
                # Check if process died early
                if self.server_process.poll() is not None:
                    logger.error("llama-server process died during startup")
                    _tail = _read_log_tail(2000)
                    if _tail:
                        logger.error(f"Server output (tail):\n{_tail}")
                    return False

                # Check health endpoint
                if self.check_server_running(desired_port):
                    elapsed = time.time() - start_time
                    logger.info(f"Server started successfully on port {desired_port} (took {elapsed:.1f}s)")
                    self._write_server_status(True, self.server_process.pid, model_preset.display_name)
                    # Propagate LLM URL to env so HARTOS resolves the correct endpoint
                    self.api_base = f'http://127.0.0.1:{desired_port}/v1'
                    self._propagate_llm_url(self.api_base)
                    # The catalog learns what serves, as it does for a kept
                    # server (rv_7b8d F-B), on the device this start put the
                    # weights on.  Before the VRAM booking below, which then
                    # writes what the spawn measured over notify_loaded's row.
                    # The server serves either way: a sync that fails is said,
                    # never a failed start.
                    try:
                        self._mark_main_model_loaded(model_preset.display_name, can_use_gpu)
                    except Exception as _sync_err:
                        logger.info(
                            f"Server on :{desired_port}: catalog sync stopped "
                            f"({_sync_err!r}); the next start that finds this "
                            f"server tries again")
                    # Detect, repair, tell (OW-1126-06; #323 A1): the person
                    # hears why the model answers on a port of its own, and
                    # which model answers while the chosen one is missing.
                    # One line, so a second does not replace it on the card.
                    _said = []
                    if _foreign_ports:
                        _said.append(
                            f"Another program is using Nunba's model port "
                            f"{', '.join(str(p) for p in _foreign_ports)}; Nunba "
                            f"started its own model on port {desired_port}.")
                    if stand_in:
                        _said.append(self._answering_for_now(chosen_preset, model_preset))
                    if _said:
                        publish_setup_progress({
                            'job_type': 'chat_model',
                            'model_name': model_preset.display_name,
                            'status': 'done',
                            'complete': True,
                            'message': ' '.join(_said),
                        })
                    if stand_in:
                        # The chosen model's missing files come back where they
                        # fit, without asking: required setup (#323 C; owner 12-03).
                        self._offer_the_chosen_model(chosen_preset, model_preset)
                    # Register VRAM allocation — canonical key 'llm', idempotent
                    if can_use_gpu:
                        vm = self._get_vram_manager()
                        if vm:
                            # GiB, measured from the file just spawned — see
                            # the sibling registration in auto_setup.
                            model_gb = model_size_gib(
                                model_preset, model_path=model_path,
                                installer=self.installer)
                            # What the model ACTUALLY took, from the delta
                            # around the spawn.  The file size is a decent
                            # stand-in while llama.cpp puts every weight in
                            # VRAM, but --cpu-moe breaks that: a mixture of
                            # experts runs its experts from system RAM, so
                            # Tiel-Coder-35B-A3B costs 2.87 GiB of card for a
                            # 21.19 GiB file.  Booking the file size there
                            # overstates the reservation by ~7x.
                            #
                            # Only replaces the figure when the delta is
                            # sane.  Another process moving during the spawn
                            # window can produce a negative or absurd number,
                            # and with no measurement the behaviour is
                            # byte-for-byte what it was before.
                            _measured_gb = None
                            try:
                                # "Started" includes a 503 still loading
                                # the weights; measure once they are in.
                                if _vram_before is not None:
                                    if self._wait_until_serving(
                                            desired_port, timeout=MODEL_LOAD_WAIT_S):
                                        _measured_gb = spawn_vram_delta_gb(
                                            _vram_before,
                                            fresh_free_vram_gb(vm))
                                    else:
                                        logger.info(
                                            "VRAM not measured: the model "
                                            "was still loading at the "
                                            "deadline; booking the file size")
                            except Exception as _post_err:
                                logger.debug(
                                    f"post-spawn VRAM read skipped: {_post_err}")

                            _booked = _measured_gb if _measured_gb else model_gb
                            book_llm_vram(
                                vm, _booked,
                                measured_file=model_path if _measured_gb else None)
                            logger.info(
                                "VRAM allocation registered: llm = %.3fGiB "
                                "(%s; file is %.3fGiB)", _booked,
                                'measured' if _measured_gb else 'from file',
                                model_gb)

                            # The projector's share, read at a start that put
                            # it on the GPU: the 'cpu_projector' need (D1).
                            if run_mode == 'gpu' and mmproj_path:
                                self._record_projector_share(
                                    mmproj_path, _llama_log_path, _log_from)

                            # Durable, per-MODEL record so a later swap can
                            # plan against what this model costs rather than
                            # re-deriving it.  Keyed by the weight FILE --
                            # four places match a preset to a row using three
                            # different rules (#112) and this needs none of
                            # them.  Best-effort throughout: a model that
                            # cannot be resolved simply has no record, which
                            # reads as "unknown", never as "free".
                            if _measured_gb:
                                try:
                                    from models.catalog import get_catalog
                                    _entry = get_catalog().get_by_weight_file(
                                        model_path)
                                    if _entry is not None:
                                        get_catalog().record_residency(
                                            _entry.id, vram_gb=_measured_gb,
                                            weight_file=os.path.basename(
                                                str(model_path)))
                                    else:
                                        logger.info(
                                            "residency not recorded: no single "
                                            "catalog row owns %s",
                                            os.path.basename(str(model_path)))
                                except Exception as _res_err:
                                    logger.info(
                                        f"residency not recorded: {_res_err}")
                    # Quick benchmark — warm up the KV cache and measure t/s
                    try:
                        import urllib.request
                        _bench_body = json.dumps({
                            "model": "local",
                            "messages": [{"role": "user", "content": "Count from 1 to 10:"}],
                            "max_tokens": 30, "temperature": 0.1, "stream": False
                        }).encode()
                        _bench_req = urllib.request.Request(
                            f"http://127.0.0.1:{desired_port}/v1/chat/completions",
                            data=_bench_body, method='POST',
                            headers={"Content-Type": "application/json"})
                        _t0 = time.time()
                        with urllib.request.urlopen(_bench_req, timeout=30) as _br:
                            _bench_resp = json.loads(_br.read())
                        _t1 = time.time()
                        _usage = _bench_resp.get("usage", {})
                        _compl_tokens = _usage.get("completion_tokens", 0)
                        _tps = _compl_tokens / max(_t1 - _t0, 0.01)
                        _mode = 'GPU' if can_use_gpu else 'CPU'
                        logger.info(
                            f"Quick benchmark: {_compl_tokens} tokens in "
                            f"{_t1 - _t0:.1f}s = {_tps:.1f} t/s "
                            f"({model_preset.display_name}, {_mode})")
                    except Exception as _bench_err:
                        logger.debug(f"Quick benchmark skipped: {_bench_err}")
                    return True

                # Log progress every 10 seconds
                elapsed = time.time() - start_time
                if int(elapsed) % 10 == 0 and int(elapsed) > 0 and elapsed - int(elapsed) < 0.6:
                    logger.info(f"Still waiting for server... ({int(elapsed)}s/{timeout_seconds}s)")

                time.sleep(0.5)

            logger.error(f"Server failed to start within timeout ({timeout_seconds}s)")
            logger.error("Run 'python test_server_debug.py' to see server output")
            self.stop_server()
            return False

        except Exception as e:
            logger.error(f"Failed to start server: {e}")
            return False

    # ── Caption Server (0.8B VLM for continuous frame captioning) ──

    def start_caption_server(self, port: int = 8081) -> bool:
        """Start the 0.8B caption server alongside the main LLM server.

        Lazy-started by HARTOS VisionService on first camera/screen frame.
        Uses the same llama-server binary, model download, and mmproj
        handling as the main server — just a smaller model on a different port.
        A missing model or projector is downloaded where it fits, without
        asking anyone: required setup (_fetch_missing_caption_files; owner
        12-03).  Without the weights this returns False and the caller's
        fallback runs; without the projector it starts without vision, as
        before, and a later start that finds it missing fetches it again.

        Args:
            port: Caption server port (default 8081, via HEVOLVE_VLM_CAPTION_PORT)

        Returns:
            True if server started and healthy
        """
        import os
        port = int(os.environ.get('HEVOLVE_VLM_CAPTION_PORT', port))

        # Already running?
        if self.check_server_running(port):
            logger.info(f"Caption server already running on port {port}")
            return True

        # One spawn per port across processes: the same lock protocol
        # start_server uses, scoped to this port.  The probe above is not a
        # lock: a model takes seconds to load and answers nothing while it
        # does, so two callers probing in that window both spawned.  Measured
        # 2026-09-26 02:11 IST: two 0.8B servers on :8081 started in the same
        # minute by different parent processes (the boot thread and the
        # vlm_caption.requested subscriber each build their own LlamaConfig);
        # the loser could not bind but held its VRAM.
        #
        # HARTOS reads this same lock before it would spawn its own 0.8B on
        # the port (Qwen08BBackend._launch_owner), so the lock's name and the
        # age under which it means "a start is in progress" are ONE
        # definition, HARTOS's: Qwen08BBackend.start_lock_path and
        # START_LOCK_STALE_S.  This file kept its own spelling and a literal
        # 120; at 300 every test here still passed while HARTOS aged the lock
        # at 120 (review of HARTOS 77a8b166b).  No fallback copy: without
        # HARTOS nothing here can tell a start in progress from a dead one,
        # and starting anyway is the incident above, so this start refuses.
        try:
            from integrations.vision.lightweight_backend import Qwen08BBackend
        except Exception as e:
            logger.error(f"Caption server on port {port} not started: HARTOS's "
                         f"caption start-lock rule is not importable ({e})")
            return False
        lock_file = Path(Qwen08BBackend.start_lock_path(port, self.config_dir))
        # The lock is TAKEN in one step (O_CREAT|O_EXCL), not checked and then
        # written: with the boot start, the camera's start and an admin load
        # arriving together, check-then-write let two or three callers all see
        # no lock and all spawn (review rv_capro F2: 2-3 servers in 5 of 5
        # trials).  A caller that finds the lock held waits, as before, for that
        # start's server or for the lock to go, and then reuses or takes it.
        held = False
        for _ in range(3):
            try:
                lock_file.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, 'w') as fh:
                    fh.write(str(os.getpid()))
                held = True
                break
            except FileExistsError:
                try:
                    lock_age = time.time() - lock_file.stat().st_mtime
                except FileNotFoundError:
                    continue            # released between the two calls: take it
                if lock_age >= Qwen08BBackend.START_LOCK_STALE_S:
                    logger.warning(f"Stale caption server lock ({lock_age:.0f}s old) "
                                   "— removing")
                    lock_file.unlink(missing_ok=True)
                    continue
                logger.info(f"Caption server start on port {port} already in "
                            f"progress (lock age: {lock_age:.0f}s) — waiting...")
                for _ in range(120):
                    time.sleep(0.5)
                    if self.check_server_running(port):
                        logger.info("Caption server started by another "
                                    "process — reusing")
                        return True
                    if not lock_file.exists():
                        break
                if self.check_server_running(port):
                    return True
                if lock_file.exists():
                    logger.warning("Caption server start by another process "
                                   "timed out")
                    return False
                # The other start ended without a server: try to take the lock.
            except Exception as e:
                # The lock cannot be made at all (a read-only config dir): start
                # without it, as this did before (logged, not silent).
                logger.warning(f"Caption server start lock not taken ({e}); "
                               f"starting without it")
                break
        else:
            logger.warning(f"Caption server on port {port}: the start lock could "
                           f"not be taken after 3 tries")
            return False
        try:
            # The other process may have finished between our probe and
            # our lock; ask again now that nobody else can be spawning.
            if self.check_server_running(port):
                logger.info(f"Caption server came up on port {port} while "
                            "we waited for the lock — reusing")
                return True
            return self._do_start_caption_server(port)
        finally:
            if held:        # only the lock this call took
                try:
                    lock_file.unlink(missing_ok=True)
                except Exception:
                    pass

    @staticmethod
    def _caption_preset():
        """The 0.8B caption preset in MODEL_PRESETS, or None."""
        return next((p for p in MODEL_PRESETS if '0.8B' in p.display_name), None)

    def _do_start_caption_server(self, port: int) -> bool:
        """The spawn itself; start_caption_server holds the per-port lock."""
        preset = self._caption_preset()
        if not preset:
            logger.error("No 0.8B model preset found")
            return False

        # A missing model or projector is downloaded where it fits, without
        # asking (required setup, owner 12-03); what was not fetched is found
        # missing below (no weights: no start; no projector: a start without
        # vision, as when a projector download failed).  The download keeps
        # the per-port start lock that start_caption_server holds fresh.
        from integrations.vision.lightweight_backend import Qwen08BBackend
        self._fetch_missing_caption_files(
            preset, lock_file=Path(Qwen08BBackend.start_lock_path(port, self.config_dir)))
        model_path = self.installer.get_model_path(preset)
        if not model_path:
            logger.error(f"Caption model not found: {preset.file_name}")
            return False

        mmproj_path = None
        if preset.has_vision and preset.mmproj_file:
            mmproj_path = self.installer.get_mmproj_path(preset)

        # Build command — same pattern as start_server but with caption-optimized flags.
        # NOTE: the installer exposes find_llama_server(), NOT get_binary_path().
        # The old caption path invented that method name and crashed at boot with
        # AttributeError, which meant the draft 0.8B never came up and HARTOS's
        # draft-first dispatcher silently fell through to the 4B main model for
        # every request. Use the same resolver the main start_server calls.
        # Version-aware, same as the main start_server path (which the comment
        # above promises).  Resolving preset-blind here spawned the 0.8B on a
        # first-existing binary while the main model ran on a version-aware
        # pick — two different llama.cpp builds serving in one app.
        binary_path = self.installer.find_llama_server(
            check_system_first=True,
            min_build=getattr(preset, 'min_build', None))
        if not binary_path:
            logger.error(
                "llama-server binary not found by installer.find_llama_server() — "
                "0.8B caption server cannot start. Run the main LLM setup first "
                "or call installer.install_llama_cpp() to provision the binary."
            )
            return False

        # ctx-size was 2048, which is right for captioning (short prompts) but
        # starves the draft-first dispatcher that shares this server on :8081.
        # Measured 2026-08-29 against the live :8081, every request rejected
        # with exceed_context_size_error / n_ctx 2048:
        #   2066 tokens -> chat returned prompt scaffold instead of an answer
        #   3223 tokens -> agent creation stalled as "your local AI is busy"
        #   4386 tokens -> Calculator sub-chain
        # Red/green on the same 4230-token prompt: ctx 2048 -> HTTP 400,
        # ctx 8192 -> HTTP 200 (prompt_tokens 4228).  VRAM cost of the whole
        # 8192 instance measured at 137 MiB on an 8 GB card (4967 -> 4830 free).
        # The main server picks its size dynamically and caps at 12288 (:1888);
        # this path is the only one that hardcoded a literal.
        #
        # Same derivation as the main server — this spawn used to hardcode
        # 2048, which is fine for captioning but starves the draft-first
        # dispatcher and the recipe pipeline that share this port.
        #
        # NOT sized to fit the agent-reuse turn, and deliberately so: that
        # prompt measured 11,236 tokens of which ~9,989 are tool schemas
        # (70 tools) against ~965 tokens of actual system+user text.  The
        # autogen MessageTokenLimiter IS working — history sits well inside
        # its 2500 budget — but tools are appended after the transform, and
        # get_tools(is_first=True) (HARTOS hart_intelligence_entry.py:4825)
        # builds the FULL catalogue without consulting req_tool or the
        # agent's own declared tools.  Growing n_ctx to swallow that would
        # hide the real fix: give each agent the tools its persona and goal
        # actually need.
        ctx_size = self._derive_ctx_size(preset, model_path=model_path)
        cmd = [str(binary_path), "--model", str(model_path),
               "--port", str(port), "--ctx-size", str(ctx_size),
               "--threads", "4"]
        if mmproj_path:
            cmd.extend(["--mmproj", str(mmproj_path), "--kv-unified"])
        can_use_gpu = (self.config.get("use_gpu", True) and
                       self.installer.binary_supports_gpu)
        # -ngl and the projector's place: the same builder as the main spawn
        # (projector_offload.md D2).  The 0.8B has no ladder of its own: 'gpu'
        # where it can, else 'cpu_only', whose --no-mmproj-offload sat in a
        # branch inside `if can_use_gpu:` and so was never written.
        cmd.extend(self._mode_flags('gpu' if can_use_gpu else 'cpu_only',
                                    mmproj_path, model_path=model_path))

        # Start.
        # startupinfo ONLY — same reasoning as the main-server spawn above: the
        # caption/draft server is long-lived, so de-duplicating must not alter
        # its spawn semantics.  Note this copy used `subprocess.SW_HIDE` while
        # the other used the literal 0 for the same field; identical values,
        # different spellings, which is how a reader loses confidence that the
        # copies agree.
        from desktop.platform_utils import get_subprocess_flags
        startupinfo = get_subprocess_flags().get('startupinfo')

        log_path = self.config_dir / "caption_server.log"
        try:
            # APPEND mode — caption-server (0.8B draft) restarts across
            # bundle updates, crashes, idle-evictions.  Truncating on
            # each spawn erased the prior crash's log, which is exactly
            # when a human needed it.  Root-cause class: truncate-on-
            # restart log loss.  See Stage-A Symptom #8, 2026-04-16.
            log_fh = open(log_path, 'a')
            try:
                import datetime as _cap_dt
                log_fh.write(
                    f"\n===== caption_server session {_cap_dt.datetime.now().isoformat()} =====\n"
                )
                log_fh.flush()
            except Exception:
                pass
            # CREATE_NO_WINDOW is required on Windows for truly headless
            # launch of a console-subsystem binary (llama-server.exe).
            # Without it, a cmd window briefly flashes during splash.
            # startupinfo SW_HIDE alone is NOT enough for console apps.
            _creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
            # env: this spawn previously passed no ``env=`` and inherited the
            # parent's, so it silently MISSED the thinking-off setting the main
            # server gets — the >10GB tier's separate 0.8B draft server would
            # have kept the task #652 defect.  ``llama_child_env()`` IS
            # os.environ.copy() plus that one key, so the inherited
            # environment is otherwise byte-identical and the spawn semantics
            # the comment above protects are unchanged.
            self._caption_process = subprocess.Popen(
                cmd, stdout=log_fh, stderr=subprocess.STDOUT,
                env=llama_child_env(),
                startupinfo=startupinfo,
                creationflags=_creationflags,
            )
            self._caption_log_fh = log_fh

            logger.info(f"Caption server starting: PID={self._caption_process.pid} "
                        f"port={port} model={preset.display_name}")

            # Wait for health
            start_time = time.time()
            while time.time() - start_time < 30:
                time.sleep(1)
                if self.check_server_running(port):
                    elapsed = time.time() - start_time
                    logger.info(f"Caption server ready on port {port} ({elapsed:.1f}s)")
                    self._write_caption_status(True, self._caption_process.pid,
                                               preset.display_name, port)
                    return True

            logger.warning(f"Caption server not healthy after 30s — check {log_path}")
            return False
        except Exception as e:
            logger.error(f"Caption server start failed: {e}")
            return False

    def _caption_files_present(self, preset) -> bool:
        """Both of the caption model's files are on disk (weights, and the
        projector when the preset has one).  The same question for the chosen
        chat model's download (_fetch_missing_files).  A model that ships an
        engram n-gram table needs it too."""
        return bool(self.installer.get_model_path(preset)) and (
            not (preset.has_vision and preset.mmproj_file)
            or bool(self.installer.get_mmproj_path(preset))) and (
            not getattr(preset, 'engram_file', None)
            or bool(self.installer.get_engram_path(preset)))

    def _fetch_missing_caption_files(self, preset, *, lock_file=None) -> None:
        """Download the caption model's missing weights or projector where
        they fit, without asking anyone: it is required setup (owner 12-03,
        verbatim: "but all required setup shd be done ssilently").  Before
        2026-10-15 this start downloaded them with no room check, on main.py's
        boot thread or its vlm_caption.requested subscriber (live proof A13,
        finding D3).  It owns no mechanism; each step is one that exists:

        * Room, checked first: core.platform_paths.free_bytes (the one
          free-disk reading at a path) where the installer downloads to,
          against the catalog size of every file that is missing -- the
          weights, the projector, or both -- each from HARTOS's one table
          (model_catalog.model_weight_bytes).  A file with no registered
          size, a disk that cannot be read, or too little room: nothing is
          downloaded (an unattended download could only end in a full disk;
          the order integrations.trends.daily_job keeps), the caller's
          fallback runs, and the setup card ends as an error saying how much
          is needed, where, and how much there is.  Held to the files' sizes
          as Nunba's other download into this folder is, the hub install
          (main.py _gguf_install_files: the weights plus the one projector,
          refused when free < need).
        * The download: the installer's download_model, which fetches
          whichever of the two files is missing (it skips one that is
          there) and reports both to its progress callback.
        * Progress: the setup card (publish_setup_progress, job_type
          vlm_caption): a step per tenth of each file, and always a line
          with no size -- the installer reports 'Download failed: <why>' as
          (0, 0, ...), and the throttle used to drop it.  The card ends as
          done, or as an error that names the installer's failure.

        ``lock_file``: the per-port start lock start_caption_server holds,
        touched on every progress step.  Its readers age it by its mtime
        (Qwen08BBackend.START_LOCK_STALE_S), so a download longer than that
        was taken for a dead start: a second start removed the lock and
        fetched the same file again.

        The flow is _fetch_missing_files, which the chosen chat model's
        download shares (#323); this names the caption model's card and
        words.
        """
        def words(missing):
            what = (f"{preset.display_name} (the small vision model)"
                    if preset.file_name in missing
                    else f"the image projector of {preset.display_name}")
            return what, f"{preset.display_name} is downloaded."

        self._fetch_missing_files(preset, words, job_type='vlm_caption', lock_file=lock_file)

    def _fetch_missing_files(self, preset, words, *, job_type, lock_file=None) -> bool:
        """Download ``preset``'s missing weights or projector where they fit,
        without asking anyone (required setup, owner 12-03): the caption
        model's flow (_fetch_missing_caption_files, whose docstring tells each
        step), with what differs passed in (#323 C).  The chosen chat model's
        download (_fetch_chosen_model) is its second caller.

          ``words(missing)`` -> (what, done): the files' name on the card and
          the done line.
          ``job_type``: the setup card it shows on.

        Any verdict but 'fits' ('no_room', or 'unknown' when a size or the
        free disk cannot be read) downloads nothing: nobody clicked for this
        download, so it never runs on a guess.  True when the files are on
        disk at the end."""
        missing, _need, verdict, why = model_files_room(self.installer, preset)
        if not missing:
            return True
        what, done_message = words(missing)

        def card(status, message, complete=False):
            publish_setup_progress({
                'job_type': job_type,
                'model_name': preset.display_name,
                'status': status,
                'complete': complete,
                'message': message,
            })

        if verdict != 'fits':
            why = f"{what} was not downloaded: {why}"
            logger.warning(why)
            card('error', why, complete=True)
            return False

        shown = [None]
        last = ['']

        def progress(done_mb, total_mb, status):
            if lock_file is not None:
                try:
                    os.utime(lock_file, None)       # a start in progress, not a dead one
                except OSError:
                    pass
            last[0] = str(status or '')
            tenth = done_mb * 10 // total_mb if total_mb else None
            # A line with no size (the installer's 'Download failed: ...')
            # is always shown; a sized one once per tenth of its file.
            if tenth is None or tenth != shown[0]:
                shown[0] = tenth
                card('loading', status)

        card('loading', f"Downloading {what}...")
        logger.info(f"Downloading {what}...")
        try:
            done = self.installer.download_model(preset, progress_callback=progress)
        except Exception as e:      # download_model catches its own; a bug is a failure too
            done, last[0] = False, f"Download failed: {e}"
        if done and self._caption_files_present(preset):
            logger.info(done_message)
            card('done', done_message, complete=True)
            return True
        failure = (last[0] if last[0].startswith('Download failed')
                   else 'the files are not complete on disk')
        message = (f"{what} did not finish downloading ({failure}). It is tried "
                   f"again the next time it is needed.")
        logger.warning(message)
        card('error', message, complete=True)
        return False

    # ── The chosen chat model's own files come back, without asking (#323 C) ──

    def _offer_the_chosen_model(self, chosen, answering):
        """Fetch ``chosen``'s missing files while ``answering`` stands in for
        it (#323): required setup, done without asking (owner 12-03), held
        to the room check (_fetch_chosen_model), on its own thread so a start
        never waits on a download.  Returns the thread."""
        thread = threading.Thread(target=self._fetch_chosen_model, args=(chosen, answering),
                                  daemon=True, name='chosen-model-setup')
        thread.start()
        return thread

    def _fetch_chosen_model(self, chosen, answering=None) -> bool:
        """Download ``chosen``, the main model the person chose, whose files are
        missing: the caption model's flow (_fetch_missing_files: the room
        check, the installer's download, the setup card), under the
        'chat_model' card, asking nobody.  ``answering``: the model on disk
        standing in for it, named on the card.  One fetch per weight file at
        a time in this process."""
        with _CHOSEN_FETCHES_LOCK:
            if chosen.file_name in _CHOSEN_FETCHES:
                logger.info(f"{chosen.display_name}: its download is already under way")
                return False
            _CHOSEN_FETCHES.add(chosen.file_name)

        def words(missing):
            what = (f"{chosen.display_name} (the chat model you chose)"
                    if chosen.file_name in missing
                    else f"the image projector of {chosen.display_name}"
                    if chosen.mmproj_file in missing
                    else f"the engram n-gram table of {chosen.display_name}")
            done = (f"{chosen.display_name} is downloaded. It answers from Nunba's next "
                    f"start" + (f"; {answering.display_name} answers until then."
                                if answering else "."))
            return what, done

        try:
            return self._fetch_missing_files(chosen, words, job_type='chat_model')
        except Exception:
            logger.exception(f"{chosen.display_name} was not downloaded")
            return False
        finally:
            with _CHOSEN_FETCHES_LOCK:
                _CHOSEN_FETCHES.discard(chosen.file_name)

    def stop_caption_server(self, port: int | None = None):
        """Stop the caption server and free GPU memory.

        The server is the PORT's, not this instance's: every caller builds its
        own LlamaConfig() (the boot thread, the event subscriber, the loader),
        so a stop that knew only self._caption_process stopped nothing when
        another instance had started the server (2026-11-29 15:57 IST: an
        unload of vlm-qwen08b, "VisionService stopped", :8081 still serving;
        review rv_facecap item 2).  With no process of its own it stops the
        llama-server listening on the caption port (_stop_caption_listener).
        """
        proc = getattr(self, '_caption_process', None)
        if not proc:
            port = int(port or self._caption_server_port())
            if port == self.config.get('server_port'):
                logger.error(f"Caption server not stopped: port {port} is the "
                             f"main model's")
                return
            if self._stop_caption_listener(port):
                self._write_caption_status(False)
                self._release_caption_vram()
            return
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=5)
                logger.info(f"Caption server stopped (PID={proc.pid})")
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            self._caption_process = None
            # Close log handle
            fh = getattr(self, '_caption_log_fh', None)
            if fh:
                try:
                    fh.close()
                except Exception:
                    pass
                self._caption_log_fh = None
            self._write_caption_status(False)
            self._release_caption_vram()

    def _release_caption_vram(self):
        vm = self._get_vram_manager()
        if vm:
            freed = vm._allocations.pop('vlm_caption', 0)
            if freed:
                logger.info(f"Released VRAM: vlm_caption = {freed:.1f}GB")

    def _nunba_started_record(self, port: int):
        """server_status.json when it records a server Nunba's own spawn
        started on ``port`` and has not stopped (running, started_by 'Nunba',
        that port), else None.  It names the PID and the model of that start
        (_write_server_status)."""
        path = (getattr(self, 'server_status_file', None)
                or Path(self.config_dir) / "server_status.json")
        try:
            with open(path, encoding='utf-8') as f:
                status = json.load(f)
        except (OSError, ValueError):
            return None
        if (isinstance(status, dict) and status.get('running')
                and status.get('started_by') == 'Nunba'
                and int(status.get('port') or 0) == int(port)):
            return status
        return None

    def _pid_nunba_started(self, port: int):
        """The PID of the server Nunba's own spawn started on ``port`` and
        recorded as running (server_status.json: running, started_by 'Nunba',
        that port), or None."""
        record = self._nunba_started_record(port)
        return (record.get('pid') or None) if record else None

    def _main_port_candidates(self) -> list:
        """The ports a main llama-server is looked for on: the configured main
        port, then llama.cpp's usual 8080 and 8081, never the caption server's
        port.  What listens there is Nunba's 0.8B caption model, not a main
        model (live 2026-09-13: the watchdog's restart took the caption server
        on :8081 for the main one).  The one list for _do_start_server's port
        scan and auto_setup's reuse of a server it found."""
        caption = self._caption_server_port()
        desired = self.config.get('server_port', 8080)
        return [p for p in dict.fromkeys([desired, 8080, 8081]) if p != caption]

    @staticmethod
    def _port_listener_pids(port) -> list | None:
        """The PIDs listening on ``port``, from the OS socket table (HARTOS
        core.resource_governor.listen_rows, the one reader of it), or None
        when the table cannot be read: "nobody listens" and "could not look"
        are different answers."""
        try:
            from core.resource_governor import listen_rows
            return sorted({r.pid for r in listen_rows((int(port),)) if r.pid})
        except Exception as e:
            logger.warning(f"Listeners on port {port} not read: the socket table "
                           f"could not be read ({e})")
            return None

    def _keep_main_server(self, port: int, preset) -> str:
        """Whether the llama-server answering on ``port`` is kept as the main
        model: the one rule for every reader that finds a server on a main
        port (#323).

        Owner 12-02: "llama config shd have the model it last started"; "if
        nunba bringsup 2b for some new vram reason then it is a regression for
        main model".  Live 12-02 19:43 IST: a Qwen3-VL-2B that a test process
        had started on :8080 was taken for the main model by its port alone,
        and saved as the choice.

          'ours'     kept: server_status.json records it as Nunba's own start
                     (_nunba_started_record), the OS socket table shows that
                     PID listening on the port (_port_listener_pids) or cannot
                     be read, and it serves ``preset``'s file.  Both checks, because the
                     record lives in the home folder and any LlamaConfig in
                     any process writes it for its own start, a test's too:
                     the PID says whose start it is, and the model keeps a
                     wrong one out whoever started it.
          'stopped'  Nunba's own start serving another model (a start from
                     before the choice changed): stopped through stop_server,
                     so the chosen model can start.
          'foreign'  anything else, or a start of ours that would not stop:
                     left running (another program's is not ours to stop)
                     and its port is not taken.  One WARNING names its PID,
                     port and model.

        The served file is /v1/models' answer; for our own start still
        loading (503) it is the model its record names.  Nothing here writes
        the choice."""
        listeners = self._port_listener_pids(port)
        record = self._nunba_started_record(port)
        own = record.get('pid') if record else None
        served = self.serving_model_file(port)
        # A socket table that cannot be read (macOS without root: psutil's
        # net_connections needs it) says nothing about whose server it is, so
        # the record and the served file decide: cannot tell is never "another
        # program's" (rv_323n F1; HARTOS model_lifecycle._llm_port_released
        # reads it the same way).
        if own and (listeners is None or own in listeners):
            if not served:
                served = next((p.file_name for p in MODEL_PRESETS
                               if p.display_name == record.get('model')), None)
            if served == preset.file_name:
                return 'ours'
            logger.info(f"Nunba's own llama-server on port {port} (PID {own}) serves "
                        f"{served or 'a model not identified'}, not "
                        f"{preset.file_name}: stopping it to start {preset.display_name}")
            self.stop_server(port=port)
            after = self._port_listener_pids(port)
            if after is not None and own not in after:
                vm = self._get_vram_manager()
                if vm is not None and hasattr(vm, 'refresh_gpu_info'):
                    try:
                        vm.refresh_gpu_info(force=True)     # its memory is free now
                    except Exception:
                        logger.debug("GPU reading not refreshed after the stop",
                                     exc_info=True)
                return 'stopped'
            logger.warning(f"Nunba's own llama-server on port {port} (PID {own}) did "
                           f"not stop: its port is not taken; {preset.display_name} "
                           f"starts on a port of its own")
            return 'foreign'
        pid = listeners[0] if listeners else None
        warned = getattr(self, '_foreign_main_servers', None)
        if warned is None:
            warned = self._foreign_main_servers = {}
        if warned.get(port) != (pid, served):
            warned[port] = (pid, served)
            logger.warning(f"Port {port} serves a llama-server Nunba did not start "
                           f"(PID {pid}, model {served or 'not identified'}): it is left "
                           f"running and its port is not taken; Nunba's own model starts "
                           f"on a port of its own")
        return 'foreign'

    @staticmethod
    def _stop_caption_listener(port: int, pid: int | None = None) -> list:
        """Stop the llama-server(s) listening on ``port``; the PIDs stopped.
        Used for the caption port and, by stop_server, for the main one;
        ``pid``: stop only that listener (the one Nunba started).

        Read from the OS socket table through HARTOS
        core.resource_governor.listen_rows (the one reader of it, which
        Qwen08BBackend._port_listener also uses), not from /health: a server
        that is still loading answers 503 and must be stopped all the same.
        Only a llama-server is stopped; anything else on the port is left and
        logged.  A table that cannot be read stops nothing."""
        try:
            import psutil
            from core.resource_governor import listen_rows
            rows = listen_rows((int(port),))
        except Exception as e:
            logger.warning(f"llama-server on port {port} not stopped: "
                           f"the socket table could not be read ({e})")
            return []
        stopped = []
        only = pid
        for pid in sorted({r.pid for r in rows if r.pid and (only is None or r.pid == only)}):
            try:
                p = psutil.Process(pid)
                name = (p.name() or '').lower()
                if 'llama-server' not in name:
                    logger.warning(f"Port {port} is held by {name} (PID={pid}), "
                                   f"not a llama-server: left running")
                    continue
                p.terminate()
                try:
                    p.wait(timeout=5)
                except psutil.TimeoutExpired:
                    p.kill()
                stopped.append(pid)
                logger.info(f"llama-server stopped (PID={pid}, port {port})")
            except psutil.NoSuchProcess:
                stopped.append(pid)
            except Exception as e:
                logger.warning(f"llama-server PID={pid} on port {port} "
                               f"could not be stopped: {e}")
        return stopped

    def _write_caption_status(self, running: bool, pid: int | None = None,
                              model: str | None = None, port: int = 8081):
        """Write caption server status for cross-app coordination."""
        status = {
            "running": running,
            "pid": pid,
            "port": port,
            "model": model,
            "started_by": "Nunba",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        for status_path in [
            self.config_dir / "caption_server_status.json",
            home_dir() / ".trueflow" / "caption_server_status.json",
        ]:
            try:
                status_path.parent.mkdir(parents=True, exist_ok=True)
                with open(status_path, 'w') as f:
                    json.dump(status, f, indent=2)
            except Exception:
                pass

    def stop_server(self, port: int | None = None):
        """Stop the llama.cpp server and release VRAM allocation.

        The server is the PORT's, not this instance's, as for the caption
        server (stop_caption_server): every caller builds its own LlamaConfig()
        (the boot thread started the 4B, HARTOS's _restart_llm builds a fresh
        one to move it), so a stop that knew only self.server_process stopped
        nothing, and the start that followed adopted the old server: a restart
        into another mode changed nothing (projector_offload.md, found
        2026-12-02).  With no process of its own it stops the server Nunba
        started on the main port: the PID its spawn wrote to server_status.json
        (_write_server_status, started_by 'Nunba'), through
        _stop_caption_listener, never on the caption server's port.  Any other
        server there is left alone: another product's llama-server is not
        Nunba's to stop (rv_proj), whether a restart, a step down or an admin
        unload asks; start_server leaves it running and starts Nunba's own on
        a port of its own (_keep_main_server, #323), and HARTOS's _restart_llm
        says the move was not made.  ``port``: stop the server Nunba started
        on that port instead of the configured main port (the port scan's own
        start of another model, _keep_main_server)."""
        if not self.server_process or port is not None:
            port = int(port or self.config.get('server_port') or 0)
            if not port or port == self._caption_server_port():
                return
            pid = self._pid_nunba_started(port)
            if not pid:
                logger.info(f"Server on port {port} not stopped: Nunba's record names no "
                            f"server it started there")
                return
            if self._stop_caption_listener(port, pid=pid):
                self._write_server_status(False, port=port)
                vm = self._get_vram_manager()
                if vm:
                    freed = vm._allocations.pop('llm', 0)
                    if freed:
                        logger.info(f"Released VRAM allocation: llm = {freed:.1f}GB")
            return
        if self.server_process:
            try:
                self.server_process.terminate()
                self.server_process.wait(timeout=5)
                logger.info("Server stopped")
            except Exception as e:
                logger.error(f"Failed to stop server gracefully: {e}")
                try:
                    self.server_process.kill()
                except Exception:
                    pass
            finally:
                self.server_process = None
                self._write_server_status(False)
                # Release VRAM allocation so TTS/vision can reclaim the space
                vm = self._get_vram_manager()
                if vm:
                    freed = vm._allocations.pop('llm', 0)
                    if freed:
                        logger.info(f"Released VRAM allocation: llm = {freed:.1f}GB")

    def queue_llama_upgrade(self) -> dict:
        """Stage a llama.cpp binary upgrade to the latest GitHub release.

        We do NOT swap the binary live.  The running llama-server (usually started
        by a DIFFERENT process during warm-up, so this instance has no
        ``server_process`` handle to stop) holds ``llama-server.exe`` open — on
        Windows you can't overwrite a running binary — and ``update_llama_cpp``
        deletes the old build before downloading.  So we just set a
        ``pending_llama_swap`` flag; ``apply_pending_llama_upgrade`` runs it at the
        next boot, before any server starts (file unlocked, single startup owner).

        Returns {queued, current_build, message}.  Instant + side-effect-free
        beyond the flag, so it's safe to call from the /api/llm/upgrade endpoint
        or the self-heal coding agent.
        """
        try:
            cur = self.installer.get_version()
        except Exception:
            cur = None
        self.config["pending_llama_swap"] = True
        self._save_config()
        logger.info(f"[llama-upgrade] queued (current b{cur}) — applies on next restart")
        return {
            "queued": True,
            "current_build": cur,
            "message": "Upgrade will download and apply on next restart. Restart Nunba to apply.",
        }

    def apply_pending_llama_upgrade(self, progress_callback=None) -> bool:
        """Apply a queued llama.cpp upgrade at boot — call BEFORE the server starts.

        No-op unless ``pending_llama_swap`` is set.  Runs ``update_llama_cpp``
        while no server is running (binary unlocked).  Clears the flag whether the
        download succeeds or fails: a failed download falls through to the normal
        first-run setup, which re-installs, so a bad release can never wedge boot
        in a retry loop.  Returns True only on a successful swap.
        """
        if not self.config.get("pending_llama_swap"):
            return False

        def _report(msg):
            logger.info(f"[llama-upgrade] {msg}")
            if progress_callback:
                try:
                    progress_callback(msg)
                except Exception:
                    pass

        _report("Applying queued llama.cpp upgrade before server start...")
        ok = False
        try:
            ok = self.installer.update_llama_cpp(progress_callback=_report)
            _report("Upgrade applied." if ok else "Upgrade download failed — keeping existing setup.")
        except Exception as e:
            _report(f"Upgrade failed: {e} — will fall back to normal setup")
        finally:
            self.config["pending_llama_swap"] = False
            self._save_config()
        return ok

    def switch_model(self, model_index: int) -> bool:
        """
        Switch to a different model at runtime. Stops current server and restarts.

        Args:
            model_index: Index into MODEL_PRESETS (0-5)

        Returns:
            True if server restarted successfully with new model
        """
        if model_index < 0 or model_index >= len(MODEL_PRESETS):
            logger.error(f"Invalid model index: {model_index}. Valid: 0-{len(MODEL_PRESETS)-1}")
            return False

        preset = MODEL_PRESETS[model_index]
        model_path = self.installer.get_model_path(preset)
        if not model_path:
            logger.error(f"Model not downloaded: {preset.display_name}")
            return False

        logger.info(f"Switching to model: {preset.display_name}")
        self.stop_server()

        # Update config
        self.config["selected_model_index"] = model_index
        self._save_config()

        started = self.start_server(model_preset=preset)

        # VERIFY THE USER-VISIBLE OUTCOME, not the furthest step reached.
        #
        # Until 2026-09-22 this returned start_server()'s bare True, and on
        # the desktop that was a LIE in the common case.  POST /api/llm/switch
        # builds a FRESH LlamaConfig per request, so `self.server_process` is
        # None and stop_server() above silently does nothing; the incumbent is
        # still up when start_server() runs, so _do_start_server's port scan
        # finds it, ADOPTS it, and returns True -- and its catalog-sync block
        # rewrites selected_model_index straight back to whatever is actually
        # loaded.  The endpoint answered {"success": true, "model_name": <the
        # NEW model>}, main.py told the orchestrator the new model was loaded
        # and booked its VRAM, and the server went on serving the OLD one.
        #
        # So ASK THE SERVER.  A switch succeeded only if the model now being
        # served is the one that was asked for.  This is deliberately a check
        # on the outcome rather than a change to the adopt branch: adopting
        # whatever main LLM is already up is CORRECT for the boot and warm-up
        # callers (it is what stops a second server taking :8080 -- the
        # 2026-09-13 incident), and those callers pass no preset.  Only a
        # caller that named a model can be disappointed by the answer.
        if started:
            serving = self.serving_model_file()
            wanted = os.path.basename(preset.file_name or '')
            if serving and wanted and serving != wanted:
                logger.error(
                    "switch to %s did NOT take effect: %s is still the model "
                    "being served.  The running server was adopted, not "
                    "replaced -- this instance holds no handle on it, so it "
                    "was never stopped.  Reporting failure rather than a "
                    "success that changed nothing.",
                    wanted, serving)
                return False

        return started

    def serving_model_file(self, port: int | None = None) -> str | None:
        """Basename of the GGUF the live main server is actually serving.

        The ONE reader of "what is loaded right now".  Asks /v1/models on
        the live port, because the config's selected_model_index records
        what was REQUESTED and the two drift apart the moment an adopt
        happens -- which is exactly the case this exists to detect.

        Returns None when nothing answers or the body carries no model, so
        a caller can tell "a different model" from "could not tell".
        """
        port = port or _find_live_llama_port() or self.config.get(
            "server_port", 8080)
        try:
            resp = requests.get(f"http://127.0.0.1:{port}/v1/models",
                                timeout=3)
            if resp.status_code != 200:
                return None
            body = resp.json()
            ident = ((body.get('data') or [{}])[0].get('id', '')
                     or (body.get('models') or [{}])[0].get('name', ''))
            # ntpath splits on both separators on every OS, as this module's
            # other served-file reads do: os.path on ubuntu or macOS keeps a
            # Windows path whole (CI run 47710153497).
            return ntpath.basename(ident) if ident else None
        except Exception as exc:
            logger.debug("serving_model_file: no answer on %s (%r)", port, exc)
            return None

    def _served_preset_index(self, port) -> int | None:
        """The MODEL_PRESETS index of the model the server on ``port`` serves,
        or None when it does not answer or serves no known preset.  The one
        "served model -> choice" reading auto_setup uses, after a start and
        when it finds this machine's own server already serving."""
        served = self.serving_model_file(port)
        if not served:
            return None
        return next((i for i, p in enumerate(MODEL_PRESETS)
                     if p.file_name == served), None)

    def get_current_model_name(self) -> str:
        """Get the display name of the currently selected model."""
        preset = self.get_selected_model_preset()
        return preset.display_name if preset else "unknown"

    def chat_completion(self, messages: list[dict], temperature: float = 0.7,
                       max_tokens: int = 1000) -> str | None:
        """
        Send a chat completion request to the server

        Args:
            messages: List of message dicts with 'role' and 'content'
            temperature: Sampling temperature
            max_tokens: Maximum tokens to generate

        Returns:
            Generated text or None if failed
        """
        if not self.check_server_running():
            logger.error("Server is not running")
            return None

        try:
            response = requests.post(
                f"{self.api_base}/chat/completions",
                json={
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                },
                timeout=60
            )

            if response.status_code == 200:
                data = response.json()
                return data.get("choices", [{}])[0].get("message", {}).get("content")
            else:
                logger.error(f"Chat completion failed: {response.status_code} - {response.text}")
                return None

        except Exception as e:
            logger.error(f"Chat completion error: {e}")
            return None


def adopt_existing_llm(installer, config=None, on_scan=None):
    """What already serves an LLM on this machine: ``(binary, endpoint)``.

    The one order for "is there an LLM here already", shared by
    initialize_llama_on_first_run (every boot while first_run is true) and
    desktop.ai_installer.AIInstaller.install_all (--install-ai):

      1. ``installer.find_llama_server()`` finds a local llama-server binary:
         ``(binary, None)``, and no scan.  The scan could then only find
         Nunba's OWN server, and adopting that as "external"
         (use_external_llm=True) suppresses the local install.
      2. Else the native endpoint scan, then the OpenAI-compatible ports;
         ``on_scan()`` runs just before.
      3. An endpoint found is adopted: saved in ``config`` (a fresh
         LlamaConfig() when none is given) as external_llm_endpoint with
         use_external_llm=True.  first_run is NOT cleared: detection answers
         "can we serve?", not "has this installation been onboarded?"
         (initialize_llama_on_first_run).  ``(None, endpoint)``.

    ``(None, None)`` when nothing serves one; nothing is saved then.
    """
    binary = installer.find_llama_server()
    if binary:
        return binary, None
    if on_scan is not None:
        on_scan()
    endpoint = scan_existing_llm_endpoints() or scan_openai_compatible_ports()
    if endpoint:
        if config is None:
            config = LlamaConfig()
        config.config["external_llm_endpoint"] = endpoint
        config.config["use_external_llm"] = True
        config._save_config()
    return None, endpoint


def initialize_llama_on_first_run(progress_callback=None, force_install=False) -> bool:
    """
    Check AI configuration at runtime.

    At install time, --setup-ai handles scanning and user consent for downloads.
    At runtime, this function:
    1. If already configured (first_run=False): return True
    2. If not configured: scan for endpoints (no downloads without consent)
    3. If endpoint found: auto-configure and use it
    4. If nothing found: return False (AI unavailable)
    With force_install none of 1-4 runs: it installs llama.cpp and the
    configured model, as below.

    Args:
        progress_callback: Optional callback for progress updates
        force_install: The person's own "Install bundled AI" (only with their
            consent).  Skips every check above, installs llama.cpp, downloads
            the configured model (MODEL_PRESETS[selected_model_index]) unless
            it is already on disk, and only then clears a saved AI server
            choice; a failed install keeps it.

    Returns:
        True if AI is available, False otherwise
    """
    config = LlamaConfig()

    # force_install is the person's own "Install bundled AI" (the setup
    # wizard, desktop/ai_installer.install_llama): it goes straight to the
    # install below.  None of the four checks before it fetches the model, so
    # each one answered "available" with no model on disk (rv_3053 F1): setup
    # marked finished after an earlier failed install, an AI server saved
    # earlier (the boot scan below saves any it finds), a llama-server another
    # product put on the box, or a running server the person passed over.

    # Check if already configured
    if not force_install and not config.is_first_run():
        logger.info("AI already configured, skipping initialization")
        return True

    # Check if external endpoint is already configured
    if (not force_install and config.config.get("use_external_llm")
            and config.config.get("external_llm_endpoint")):
        logger.info("External LLM endpoint configured")
        return True

    # A local llama is already installed, else an endpoint is scanned for and
    # adopted (no downloads at runtime without consent): adopt_existing_llm.
    installer = LlamaInstaller()

    def _scanning():
        logger.info("First run - scanning for AI services...")
        if progress_callback:
            progress_callback("Scanning for AI services...")

    # The person's "Install bundled AI" adopts nothing: no binary is looked
    # for and no endpoint is scanned for (see force_install above).
    _existing_binary, existing_endpoint = (None, None) if force_install else (
        adopt_existing_llm(installer, config, on_scan=_scanning))
    if _existing_binary:
        # Nothing to download — but deliberately DO NOT mark_first_run_complete()
        # here.  Finding a binary means "no install needed"; it does not mean the
        # user has been onboarded, and this function runs on EVERY boot while
        # first_run is true (app.py:9605 gates the AI-init thread on it).
        #
        # It used to clear the flag, which made first_run unsettable by hand:
        # set it true, launch, and this line reverted it before the wizard gate
        # at app.py:3026 ever read it.  find_llama_server() also searches paths
        # Nunba does not own — on the machine that reported this it returned
        # ~/.trueflow/llama.cpp/.../llama-server.exe, another product's build —
        # so "setup is complete" was being concluded from a foreign install.
        #
        # Note the asymmetry that makes this a defect rather than a preference:
        # the CONSUMER of first_run=False (app.py:3026) demands binary AND
        # (model OR custom_api) AND already-configured.  Clearing it on the
        # binary alone made this producer strictly more permissive than its own
        # consumer.  The flag is still cleared by the two producers that
        # represent real completion — llama_config.py:1127 (a model was selected
        # and applied) and app.py:3888 (an external endpoint was configured).
        logger.info(f"Local llama.cpp already installed at {_existing_binary} — "
                    "no download needed (first_run left as-is; setup completion "
                    "is recorded when a model or endpoint is actually chosen)")
        return True

    if existing_endpoint:
        logger.info(f"Found existing LLM endpoint: {existing_endpoint['name']}")
        if progress_callback:
            progress_callback(f"Found: {existing_endpoint['name']}")

        # adopt_existing_llm saved the found endpoint, so the LLM is usable /
        # autostarts.
        # Deliberately NOT mark_first_run_complete(): detection answers "can we
        # serve?", first_run answers "has this installation been onboarded?".
        # Fusing them let a boot-time probe silently overwrite an explicit
        # first_run=true, so the wizard could never be re-triggered by hand.
        #
        # "the endpoint is probably our own llama-server anyway" does not hold
        # for THIS branch: it sets use_external_llm=True, i.e. it exists
        # precisely for servers Nunba did NOT start (Ollama, LM Studio, a stray
        # :8080). adopt_existing_llm's _save_config() persists the endpoint, so
        # the capability is configured either way — only the onboarding flag is
        # left to its rightful owners: auto_setup() (llama_config.py:1127, via
        # the POST route main.py:1929) and the wizard (app.py:3888), both of
        # which represent a real user action.
        logger.info(f"Auto-configured external LLM: {existing_endpoint['base_url']}")
        return True

    # No existing endpoints found (said only when a scan ran: the person's
    # "Install bundled AI" scans for none)
    if not force_install:
        logger.info("No AI services found. AI features will be unavailable.")
        if progress_callback:
            progress_callback("No AI services found")

    # Only install if explicitly requested (with user consent)
    if force_install:
        logger.info("Force install requested - installing Llama.cpp...")
        if progress_callback:
            progress_callback("Installing local AI...")

        def install_progress(msg):
            logger.info(msg)
            if progress_callback:
                progress_callback(msg)

        if not installer.install_llama_cpp(install_progress):
            logger.error("Failed to install llama.cpp")
            return False

        # Update GPU config based on what was actually installed
        if installer.binary_supports_gpu:
            logger.info("Enabling GPU acceleration (binary supports it)")
            config.config["use_gpu"] = True
        else:
            logger.info("GPU acceleration disabled (binary is CPU-only)")
            config.config["use_gpu"] = False

        config._save_config()

        # Download default model
        preset = MODEL_PRESETS[config.config.get("selected_model_index", 0)]

        if installer.is_model_downloaded(preset):
            logger.info(f"Model already downloaded: {preset.display_name}")
        else:
            def download_progress(downloaded_mb, total_mb, status):
                logger.info(status)
                if progress_callback:
                    progress_callback(status)

            if not installer.download_model(preset, download_progress):
                # The person's saved outside AI server (Ollama, an external
                # endpoint) stays as it was: it is replaced only once the
                # bundled model is on disk (audit F4 of 9dfb52a2).
                logger.error("Failed to download model")
                return False
            logger.info(f"Model downloaded successfully: {preset.display_name}")

        # The bundled model is on disk: local AI from now on, so any saved
        # outside server goes.
        config.config["use_external_llm"] = False
        config.config.pop("external_llm_endpoint", None)
        config.mark_first_run_complete()
        return True

    # No AI available (user skipped setup and no external endpoints found)
    return False


def get_active_llm_endpoint() -> dict | None:
    """
    Get the currently active LLM endpoint (external or local).

    Returns:
        Dict with endpoint info: {"name", "base_url", "completions", "type"}
        or None if no endpoint is configured/available
    """
    config = LlamaConfig()

    # Check if using external endpoint
    if config.config.get("use_external_llm") and config.config.get("external_llm_endpoint"):
        endpoint = config.config["external_llm_endpoint"]

        # Verify it's still available
        try:
            health_url = endpoint["base_url"] + "/v1/models"
            # For Ollama, use different endpoint
            if endpoint.get("type") == "ollama":
                health_url = endpoint["base_url"] + "/api/tags"

            response = requests.get(health_url, timeout=2)
            if response.status_code == 200:
                return endpoint
        except Exception:
            pass

        # External endpoint not available, fall back to local
        logger.warning(f"External endpoint {endpoint['name']} not available")

    # Use local llama.cpp endpoint — prefer the port the last health
    # probe found alive (orchestrator-assigned, e.g. 8082) over the
    # stale config default (8080).  See `_find_live_llama_port()` for
    # the shared probe.  Regression captured 2026-05-14 (RequestID
    # 30b02e45): server bound on 8082, get_llama_endpoint returned
    # 8080 from cached config — every chat → connection refused →
    # "Starting AI engine" stub returned to UI on a 30s loop.
    port = _find_live_llama_port() or config.config.get("server_port", 8080)
    return {
        "name": "Nunba Local AI",
        "base_url": f"http://localhost:{port}",
        "completions": f"http://localhost:{port}/v1/completions",
        "type": "openai"
    }


_cached_config = None
# Module-level: last port observed responding to /health, populated by
# _find_live_llama_port().  Lets get_llama_endpoint() agree with
# check_llama_health() about which port to talk to (the SEND side now
# matches the probe side — previously they diverged when the
# orchestrator started llama-server on a non-default port).
_last_healthy_llama_port: int | None = None

def _get_cached_config():
    """Return a module-level LlamaConfig singleton to avoid repeated GPU detection."""
    global _cached_config
    if _cached_config is None:
        _cached_config = LlamaConfig()
    return _cached_config


# Short TTL for the port-scan result.  Deliberately small: this is a LIVENESS
# probe, so a stale "alive" is worse than a redundant scan.  3s collapses the
# per-model storm below while still noticing a dead llama within one UI refresh.
_LLAMA_PORT_TTL_S = 3.0
# None means "never probed".  NOT 0.0: time.monotonic() is uptime-based, so on a
# freshly-booted box it can itself be < _LLAMA_PORT_TTL_S, and `now - 0.0` would
# then look like a fresh cache entry — the first call would return the initial
# None without ever hitting the network.
_llama_port_probed_at: float | None = None
_llama_port_cached: int | None = None


def invalidate_llama_port_cache() -> None:
    """Force the next liveness probe to hit the network.

    Call after anything that changes whether a llama-server is listening —
    `_write_server_status` does this for both spawn and stop.  Tests that mock
    `requests.get` also need it, because a preceding unmocked call can leave a
    real result cached inside the TTL.
    """
    global _llama_port_probed_at
    _llama_port_probed_at = None


def _find_live_llama_port(force: bool = False) -> int | None:
    """Probe known llama.cpp ports (config + 8082/8081/8080) and return
    the FIRST one whose /health answers 200.  Single source of truth for
    "which port is live".  Result is cached for _LLAMA_PORT_TTL_S.

    Args:
        force: skip the cache and re-probe (use after start/stop of a server).

    Returns:
        Port number (int) if any responds, else None.

    PERF (task #597, profiled 2026-08-03): this used to re-scan on EVERY call
    and had no cache — `_last_healthy_llama_port` was written but never read
    back.  models/orchestrator.LlamaLoader.is_loaded() calls it once PER MODEL,
    and model_orchestrator.get_status() loops every catalog entry, so
    GET /api/admin/models paid the full scan N times.  With 8081 and 8082 shut,
    each scan burns two 1s timeouts before reaching the live 8080 — measured
    22s for one request (py-spy caught all three samples parked in
    create_connection under _find_live_llama_port).

    Two other costs fixed here:
      * `localhost` -> `127.0.0.1`.  On Windows localhost resolves to ::1 AND
        127.0.0.1; a closed port can burn the whole timeout on the IPv6 attempt
        before falling back.  Pinning IPv4 skips that.
      * timeout 1s -> 0.4s.  This is loopback; a llama-server that has not
        accepted a connection in 400ms is not "just slow".

    NEGATIVE results are cached too — otherwise a fully-stopped llama (the worst
    case, all four ports dead) still pays 4 timeouts per model.
    """
    global _last_healthy_llama_port, _llama_port_probed_at, _llama_port_cached
    now = time.monotonic()
    if (not force and _llama_port_probed_at is not None
            and (now - _llama_port_probed_at) < _LLAMA_PORT_TTL_S):
        return _llama_port_cached

    config = _get_cached_config()
    config_port = config.config.get("server_port", 8080)
    found: int | None = None
    for _port in dict.fromkeys([config_port, 8082, 8081, 8080]):
        try:
            response = requests.get(
                f"http://127.0.0.1:{_port}/health", timeout=0.4)
            if response.status_code == 200:
                _last_healthy_llama_port = _port
                found = _port
                break
        except Exception:
            continue

    _llama_port_cached = found
    _llama_port_probed_at = now
    return found


def check_llama_health() -> bool:
    """
    Check if llama.cpp server is running and healthy.

    Returns:
        True if llama.cpp server is available and responding, False otherwise
    """
    return _find_live_llama_port() is not None


def get_llama_endpoint() -> str:
    """
    Get the base URL for the llama.cpp server.

    Returns:
        Base URL string like "http://localhost:8080"
    """
    config = _get_cached_config()
    port = config.config.get("server_port", 8080)
    return f"http://localhost:{port}"


def get_llama_info() -> dict:
    """
    Get information about the running llama.cpp server.

    Returns a status dict in EVERY case — never an empty dict.  Callers
    (admin UI + diagnostic probes) rely on the presence of a 'running'
    key; previously we returned ``{}`` when health-check failed, which
    forced every caller to probe `.get('running', False)` defensively.

    Returns:
        Dict with at minimum `running` (bool) and `port` (int), plus
        `models` / `endpoint` / `error` when the server is reachable.
    """
    config = _get_cached_config()
    port = config.config.get("server_port", 8080)

    if not check_llama_health():
        return {"running": False, "port": port, "endpoint": f"http://localhost:{port}"}

    try:
        response = requests.get(f"http://localhost:{port}/v1/models", timeout=2)
        if response.status_code == 200:
            data = response.json()
            models = data.get("models", data.get("data", []))
            return {
                "running": True,
                "port": port,
                "models": models,
                "endpoint": f"http://localhost:{port}"
            }
    except Exception as e:
        return {"running": True, "port": port,
                "endpoint": f"http://localhost:{port}",
                "error": f"{type(e).__name__}: {e}"}

    return {"running": True, "port": port, "endpoint": f"http://localhost:{port}"}


if __name__ == "__main__":
    # Test configuration and server
    logging.basicConfig(level=logging.INFO)

    def progress(msg):
        print(f"[Progress] {msg}")

    # Initialize on first run
    if initialize_llama_on_first_run(progress):
        print("Initialization successful!")

        # Try to start server
        config = LlamaConfig()
        if config.start_server():
            print("Server started successfully!")

            # Test chat completion
            response = config.chat_completion([
                {"role": "user", "content": "Hello! Say hi in one sentence."}
            ])
            print(f"AI Response: {response}")

            config.stop_server()
        else:
            print("Failed to start server")
    else:
        print("Initialization failed")
