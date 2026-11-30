"""
ModelCatalog — Nunba shim.

Re-exports the canonical ModelCatalog from HARTOS and adds Nunba-specific
subsystem populators (LLM presets from llama_installer, TTS engines from
tts_engine).  All existing ``from models.catalog import ...`` imports
continue to work unchanged.

The singleton is shared with HARTOS so that BOTH
``integrations.service_tools.model_catalog.get_catalog()`` and
``models.catalog.get_catalog()`` return the same instance.
"""

import logging

# Access the HARTOS module for shared singleton management
import integrations.service_tools.model_catalog as _hartos_mod

# ── Re-export canonical types from HARTOS ─────────────────────────
from integrations.service_tools.model_catalog import (  # noqa: F401
    BACKENDS,
    MODEL_TYPES,
    SOURCES,
    ModelCatalog,
    ModelEntry,
    ModelType,
    gguf_fits_gpu,
    llama_gguf_compute_requirements,
)

logger = logging.getLogger('NunbaModelCatalog')


# ── Nunba-specific subsystem populators ───────────────────────────
# These are registered as callbacks on the catalog so HARTOS itself
# never imports from llama.* or tts.* (avoids circular deps).

def populate_llm_presets(catalog: ModelCatalog) -> int:
    """Import MODEL_PRESETS from llama_installer into the catalog."""
    added = 0
    try:
        from llama.llama_installer import (
            MODEL_PRESETS,
            QWEN35_RUNTIME_FAMILY,
            model_size_bytes,
            model_size_gib,
        )
        for i, preset in enumerate(MODEL_PRESETS):
            slug = preset.display_name.lower().replace(" ", "-").replace("(", "").replace(")", "")
            entry_id = f'llm-{slug}'
            if catalog.already_registered(entry_id):
                continue
            # ONE conversion (llama_installer.model_size_bytes) rather than a
            # local `/ 1024.0`, which is how six sites each ended up asserting
            # a unit the preset table did not actually guarantee.
            weight_bytes = model_size_bytes(preset)
            vram_est = model_size_gib(preset)
            files = {'model': preset.file_name, 'repo': preset.repo_id}
            if preset.has_vision and preset.mmproj_file:
                files['mmproj'] = preset.mmproj_file
                # mmproj_source is the HF filename (e.g. "mmproj-F16.gguf");
                # mmproj is the unique local name (e.g. "mmproj-Qwen3.5-4B-F16.gguf").
                # Storing both lets downstream code (LlamaLoader, etc.) work
                # purely from the catalog without re-importing MODEL_PRESETS.
                files['mmproj_source'] = preset.mmproj_source_file or preset.mmproj_file
            # weight_bytes rides along so the entry -> preset -> entry round
            # trip is lossless.  disk_gb is rounded to one decimal for
            # display, so reconstructing a size from it alone dropped ~43 MiB
            # on the 4B (2910 out, 2867 back) — every catalog-driven load.
            caps = {'has_vision': preset.has_vision,
                    'weight_bytes': weight_bytes}
            # The preset declares its runtime family; llama_config keys its
            # context sizing and sampler flags off the same attribute.
            if getattr(preset, 'runtime_family', None) == QWEN35_RUNTIME_FAMILY:
                caps['context_length'] = 256000
                caps['chat_template'] = 'jinja'

            tags = ['local']
            if preset.has_vision:
                tags.append('vision')
            if i == 0:
                tags.append('recommended')

            entry = ModelEntry(
                id=entry_id,
                name=preset.display_name,
                model_type=ModelType.LLM,
                source='huggingface',
                repo_id=preset.repo_id,
                files=files,
                vram_gb=round(vram_est, 1),
                ram_gb=round(vram_est * 1.2, 1),
                disk_gb=round(vram_est, 1),
                backend='llama.cpp',
                supports_gpu=True,
                supports_cpu=True,
                supports_cpu_offload=False,
                idle_timeout_s=0,
                min_build=preset.min_build,
                capabilities=caps,
                quality_score=min(0.5 + (preset.size_mb / 20000), 0.95),
                speed_score=max(0.3, 1.0 - (preset.size_mb / 25000)),
                priority=90 - i * 5,
                tags=tags,
                auto_load=i == 0,
            )
            catalog.register(entry, persist=False)
            added += 1
    except ImportError:
        logger.debug("llama_installer not available, skipping LLM presets")
    return added


def populate_tts_engines(catalog: ModelCatalog) -> int:
    """No-op — HARTOS tts_router.populate_tts_catalog() is now the canonical TTS populator.

    TTS engine entries are registered directly by HARTOS via the tts_router subsystem
    (integrations/tts/tts_router.py → populate_tts_catalog()).  Nunba's tts_engine.py
    reads back from the catalog via _get_engine_capabilities() / _get_lang_preference()
    rather than maintaining its own capability matrix.  This function is intentionally
    left as a no-op so the populator slot remains registered without double-registering
    TTS entries that HARTOS already owns.
    """
    return 0


def populate_media_gen(catalog: ModelCatalog) -> int:
    """Register music (ACE Step 1.5) and video (LTX2) generation models."""
    added = 0

    # Use canonical ID 'audio_gen-acestep' matching HARTOS service_tool_map +
    # fallback populator.  Avoids duplicate catalog entry (task #278).
    # already_registered, not get(): during a populate it CLAIMS the entry,
    # so the stale sweep never reads "exists, skipped" as "abandoned"
    # (HARTOS 0091a0500; the one question every populator asks).
    _existing = (catalog.get('audio_gen-acestep')
                 if catalog.already_registered('audio_gen-acestep') else None)
    if not _existing:
        catalog.register(ModelEntry(
            id='audio_gen-acestep',
            name='ACE Step 1.5 (Music Generation)',
            model_type=ModelType.AUDIO_GEN,
            source='huggingface',
            repo_id='ACE-Step/ACE-Step-v1-3.5B',
            vram_gb=6.0,
            ram_gb=8.0,
            disk_gb=7.0,
            backend='torch',
            supports_gpu=True,
            supports_cpu=True,
            supports_cpu_offload=True,
            cpu_offload_method='torch_to_cpu',
            idle_timeout_s=300,
            quality_score=0.9,
            speed_score=0.6,
            priority=80,
            languages=['en'],  # lyrics language — generation is universal
            tags=['local', 'music', 'generative'],
            auto_load=False,
        ), persist=False)
        added += 1
    else:
        # HARTOS's fallback populator (model_catalog.py:660) registers
        # audio_gen-acestep with a narrower surface:
        #   tags=['local', 'audio_gen']                (no music/generative)
        #   supports_cpu = (vram < 5)  →  False for 6.0GB VRAM
        #   idle_timeout_s = 600
        # Nunba is the desktop shell that surfaces these models to end
        # users, so the user-facing surface is OWNED here. Merge the
        # Nunba-canonical values onto the existing entry via the catalog's
        # single-writer override() API (task #330) — direct ``_existing.X
        # = Y`` mutation would bypass the catalog lock + dirty flag + log
        # and create a parallel write path into a shared mutable.
        _tags = list(_existing.tags or [])
        for _t in ('local', 'music', 'generative'):
            if _t not in _tags:
                _tags.append(_t)
        catalog.override(
            'audio_gen-acestep',
            # tags preserve whatever HARTOS added (e.g. capabilities flags
            # aren't touched — tags is the only collection we amend).
            tags=_tags,
            # supports_cpu=True → acestep can degrade to CPU via torch_to_cpu
            # offload; HARTOS's heuristic `vram<5` is too strict for our use
            # case (we explicitly set supports_cpu_offload=True).
            supports_cpu=True,
            # idle_timeout_s=300 → matches the 5-minute eviction budget Nunba
            # docs advertise for media-gen models; HARTOS's 600s is an LLM
            # default that leaves acestep resident too long on low-VRAM desks.
            idle_timeout_s=300,
        )

    if not catalog.already_registered('video_gen-ltx2'):
        catalog.register(ModelEntry(
            id='video_gen-ltx2',
            name='LTX Video 2 (via wan2gp)',
            model_type=ModelType.VIDEO_GEN,
            source='huggingface',
            repo_id='Lightricks/LTX-Video-2',
            vram_gb=8.0,
            ram_gb=12.0,
            disk_gb=10.0,
            backend='sidecar',
            supports_gpu=True,
            supports_cpu=False,
            supports_cpu_offload=True,
            cpu_offload_method='torch_to_cpu',
            idle_timeout_s=300,
            quality_score=0.92,
            speed_score=0.4,
            priority=80,
            languages=[],  # language-agnostic (text prompt)
            tags=['local', 'video', 'generative'],
            auto_load=False,
        ), persist=False)
        added += 1

    return added


# ── Singleton (shared with HARTOS module) ─────────────────────────
_populators_registered = False


def _register_nunba_populators(catalog: ModelCatalog):
    """Register Nunba-specific populators (LLM presets, TTS engines, media gen)."""
    global _populators_registered
    if _populators_registered:
        return
    catalog.register_populator('llm_presets', populate_llm_presets)
    catalog.register_populator('tts_engines', populate_tts_engines)
    catalog.register_populator('media_gen', populate_media_gen)
    _populators_registered = True


# Cache enforcement so we don't walk every entry on every get_catalog()
# call.  HARTOS's ModelCatalog has no mutation counter, so the guard keys on
# the entry count: it re-runs only when that changes.
_business_rules_enforced_at: int = -1


def _enforce_nunba_business_rules(catalog: ModelCatalog) -> None:
    """Apply Nunba-owned business rules AFTER all populators have run.

    Two of them, behind one entry-count guard:

    * Re-apply Nunba's media-gen overrides (populate_media_gen), which a
      HARTOS built-in undoes on a fresh catalog; see the comment below.
    * Tag every entry 'local'.  HARTOS is upstream; its populators (e.g.
      MakeItTalk TTS, the 11 sherpa/faster-whisper STT variants) don't know
      Nunba's local-first tagging convention.  We normalise in a single
      pass rather than force every HARTOS populator to import Nunba
      conventions.  Invariant guarded by `test_has_local_tag` against every
      exposed entry.
    """
    global _business_rules_enforced_at
    version = getattr(catalog, '_mutation_count',
                      getattr(catalog, 'version', None))
    # Fall back to entry-count fingerprint when the catalog doesn't expose
    # a counter — still skips the walk on read-only repeats.
    if version is None:
        version = len(catalog.list_all())
    if version == _business_rules_enforced_at:
        return
    # populate_media_gen again, now that HARTOS's built-ins have run.  App
    # populators run FIRST in populate_from_subsystems, and on a fresh
    # catalogue HARTOS's _populate_audiogen_models then deletes every
    # audio_gen-* row without capabilities -- the one Nunba just registered
    # -- and registers its own narrower audio_gen-acestep.  Measured on an
    # empty NUNBA_DATA_DIR: first boot tags ['local', 'audio_gen'], second
    # boot adds 'music'/'generative' through populate_media_gen's override
    # branch.  This run takes that branch on the first boot too.
    # TODO(remove when HARTOS's _populate_audiogen_models skips the ids an
    # app populator claimed in the same run, self._claimed_this_run): then
    # Nunba's row survives the first boot and this second run is redundant.
    populate_media_gen(catalog)
    for entry in catalog.list_all():
        tags = list(entry.tags or [])
        if 'local' not in tags:
            tags.append('local')
            entry.tags = tags
    _business_rules_enforced_at = version


def get_catalog() -> ModelCatalog:
    """Get or create the global ModelCatalog singleton.

    Shares the singleton with HARTOS's model_catalog module so that
    both import paths return the same instance.  Registers Nunba-specific
    LLM/TTS populators before the first auto-populate runs.
    """
    if _hartos_mod._catalog_instance is not None:
        _register_nunba_populators(_hartos_mod._catalog_instance)
        _enforce_nunba_business_rules(_hartos_mod._catalog_instance)
        return _hartos_mod._catalog_instance

    with _hartos_mod._catalog_lock:
        if _hartos_mod._catalog_instance is None:
            inst = ModelCatalog()
            _register_nunba_populators(inst)
            # Populate EVERY time, through the one populate, exactly as
            # HARTOS's get_catalog does since 20cf5ad1c.  This used to keep
            # its own copy of the guard that change removed -- populate only
            # when empty, else loop the app populators by hand -- so a
            # catalogue opened here first never learned about a model a
            # built-in populator shipped after the file was written
            # (measured: tts-piper dropped from a copy of the owner's live
            # catalogue came back through HARTOS's get_catalog, not this
            # one).  The refresh costs nothing already there: Nunba's
            # populators ask already_registered, which claims what they
            # skip, so the stale sweep keeps it.  (Measured without those
            # claims too: still nothing lost, because llm-* is not an
            # auto-prefix and the two media ids are claimed by HARTOS's own
            # populators -- the claims remove that dependency.)
            # tests/test_nunba_get_catalog_refreshes.py.
            inst.populate_from_subsystems()
            _enforce_nunba_business_rules(inst)
            _hartos_mod._catalog_instance = inst
        else:
            _register_nunba_populators(_hartos_mod._catalog_instance)
            _enforce_nunba_business_rules(_hartos_mod._catalog_instance)
    return _hartos_mod._catalog_instance
