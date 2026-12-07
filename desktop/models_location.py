"""The models folder the person chose takes the new model downloads and voice-engine venvs
of HARTOS's model storage, not only the chat model's (#149).

Owner 2026-12-05: "we shd be able to tell which disk to use as model download folder"
and "fix em all so that nothing is a constraint coz of storage".  Model Management's
"Model storage location" (POST /api/admin/models/storage-path) saves the folder as
llama_config.json's ``models_dir``; until now only the chat model's downloads read it.

The folder is read by the one rule the chat model already uses
(LlamaInstaller.resolve_models_dir).  When it is the default (~/.nunba/models) nothing
changes.  Otherwise the variables HARTOS's own resolvers already read are pointed under
it at start, before those stores are used (app.py and main.py call
apply_saved_models_location first):

    HEVOLVE_MODEL_DIR          <folder>/engines      model_storage.get_base_dir (singer, face, ...)
    NUNBA_VENV_ROOT_OVERRIDE   <folder>/venvs        core.venv_paths.venv_root (voice-engine venvs)
    PIP_CACHE_DIR              <folder>/pip-cache    pip's download cache for every setup

Nothing already on disk moves or is fetched again.  The roots in use until now are named
in HEVOLVE_MODEL_DIR_EARLIER and NUNBA_VENV_ROOT_EARLIER, and a model or venv already set
up there is used where it is, its output written beside it (model_storage.get_tool_dir,
core.venv_paths.venv_path).  A variable already set (an operator's, a test's) is left as
it is.  The folder applies from the next start.

Not yet following the chosen folder (stated, not hidden; review rv_149_148_parallel F2-F4):
the Hugging Face cache (HF_HOME: voice setup's own cache check,
tts.package_installer._hf_cache_model_dir, still reads the home cache, so it moves only
when that reader follows huggingface_hub's own HF_HUB_CACHE), the torch hub cache, pip's
temporary build folder, and the stores that spell ~/.hevolve/models themselves
(speaker_turns, voiceprint, hf_model_resolver, model_onboarding's GGUF folder, the
luxtts / neutts / pocket_tts folders, gpu_worker's default).  A tool already set up on the
old drive keeps growing there, a resumed partial download included, and a second change
of folder looks back only to the default roots.
"""
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)


def models_location_env(folder, default_folder) -> dict:
    """The variables a chosen models ``folder`` sets: {} for the default folder.  Sets nothing."""
    folder = Path(folder).resolve()
    # Both resolved: the saved folder is (resolve_models_dir), the default is not.
    if folder == Path(default_folder).resolve():
        return {}
    from core.platform_paths import default_models_root
    from core.venv_paths import default_venv_root
    return {
        'HEVOLVE_MODEL_DIR': str(folder / 'engines'),
        'HEVOLVE_MODEL_DIR_EARLIER': default_models_root(),
        'NUNBA_VENV_ROOT_OVERRIDE': str(folder / 'venvs'),
        'NUNBA_VENV_ROOT_EARLIER': default_venv_root(),
        'PIP_CACHE_DIR': str(folder / 'pip-cache'),
    }


def apply_saved_models_location(installer=None) -> dict:
    """Point HARTOS's stores at the saved models folder; returns what was set.

    ``installer`` answers models_dir / default_models_dir (a LlamaInstaller when
    None, which reads the saved folder; a test run's home is its own,
    NUNBA_TEST_HOME).  Never raises: a folder that cannot be read leaves every
    store where it was."""
    try:
        if installer is None:
            from llama.llama_installer import LlamaInstaller
            installer = LlamaInstaller()
        wanted = models_location_env(installer.models_dir,
                                     installer.default_models_dir)
    except Exception:
        logger.warning('The chosen models folder was not read; every store stays '
                       'where it was', exc_info=True)
        return {}
    applied = {}
    for name, value in wanted.items():
        if os.environ.get(name, '').strip():
            continue
        os.environ[name] = value
        applied[name] = value
    if applied:
        logger.info('Models folder %s: new model downloads, venvs and pip cache go under it '
                    '(%s)', installer.models_dir, ', '.join(sorted(applied)))
    return applied
