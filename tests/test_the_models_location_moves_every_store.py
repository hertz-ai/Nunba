"""The models folder the person chose takes every store's new downloads, not only the chat
model's (#149).

Owner 2026-12-05: "we shd be able to tell which disk to use as model download folder we coded
for this earlier" / "fix em all so that nothing is a constraint coz of storage".  Model
Management's "Model storage location" saved llama_config.json's models_dir, and only the chat
model read it: HARTOS model storage (ACE-Step, the face engine, DiffRhythm, the background
remover), the voice-engine venvs and the download caches all stayed on C:.

desktop/models_location.py maps the one saved folder onto each store's own variable at start,
before Hugging Face or HARTOS's model storage is imported; HARTOS keeps what was set up before in
place (tests/unit/test_a_chosen_models_folder_keeps_the_old_models.py there).

    python -m pytest tests/test_the_models_location_moves_every_store.py -q
"""
import os
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from core import platform_paths, venv_paths

from desktop import models_location as ml

ROOT = Path(__file__).resolve().parents[1]
STORE_VARS = ('HEVOLVE_MODEL_DIR', 'HEVOLVE_MODEL_DIR_EARLIER', 'NUNBA_VENV_ROOT_OVERRIDE',
              'NUNBA_VENV_ROOT_EARLIER', 'PIP_CACHE_DIR')


@pytest.fixture
def env(tmp_path):
    """The process environment, restored whole after the test: apply_saved_models_location
    writes os.environ itself (review rv_149 C3)."""
    with patch.dict(os.environ):
        for name in STORE_VARS:
            os.environ.pop(name, None)
        os.environ['PIP_CACHE_DIR'] = str(tmp_path / 'operator_pip')
        yield tmp_path


def _env_for(tmp, chosen):
    return ml.models_location_env(chosen, tmp / '.nunba' / 'models')


def test_the_default_folder_moves_nothing(env):
    default = env / '.nunba' / 'models'
    assert ml.models_location_env(default, default) == {}


def test_a_chosen_folder_takes_every_store(env):
    chosen = env / 'F' / 'NunbaModels'
    got = _env_for(env, chosen)
    chosen = chosen.resolve()
    assert got['HEVOLVE_MODEL_DIR'] == str(chosen / 'engines')
    assert got['NUNBA_VENV_ROOT_OVERRIDE'] == str(chosen / 'venvs')
    assert got['PIP_CACHE_DIR'] == str(chosen / 'pip-cache')
    # Not yet: the Hugging Face and torch caches (rv_149_148_parallel F2/F3, docstring).
    assert 'HF_HOME' not in got and 'TORCH_HOME' not in got
    # What was set up before is named, so it is used where it is and never fetched again.
    assert got['HEVOLVE_MODEL_DIR_EARLIER'] == platform_paths.default_models_root()
    assert got['NUNBA_VENV_ROOT_EARLIER'] == venv_paths.default_venv_root()


class _Installer:
    def __init__(self, models_dir, default_models_dir):
        self.models_dir, self.default_models_dir = models_dir, default_models_dir


def test_the_saved_folder_is_applied_and_a_set_variable_kept(env):
    applied = ml.apply_saved_models_location(
        _Installer(env / 'chosen', env / '.nunba' / 'models'))
    assert os.environ['HEVOLVE_MODEL_DIR'] == str((env / 'chosen' / 'engines').resolve())
    assert os.environ['PIP_CACHE_DIR'] == str(env / 'operator_pip')
    assert 'PIP_CACHE_DIR' not in applied
    assert applied['NUNBA_VENV_ROOT_OVERRIDE'] == str((env / 'chosen' / 'venvs').resolve())


def test_a_folder_that_cannot_be_read_moves_nothing(env):
    class Broken:
        @property
        def models_dir(self):
            raise OSError('config unreadable')
        default_models_dir = env / '.nunba' / 'models'
    assert ml.apply_saved_models_location(Broken()) == {}
    assert 'HEVOLVE_MODEL_DIR' not in os.environ


def test_the_environment_is_left_as_it_was_after_these_tests():
    """rv_149 C3: the fixture's patch.dict puts back what apply_saved_models_location wrote."""
    assert os.environ.get('HEVOLVE_MODEL_DIR_EARLIER', '') != platform_paths.default_models_root()


def _source(name):
    return (ROOT / name).read_text(encoding='utf-8').replace('\r\n', '\n')


@pytest.mark.parametrize('entry', ['app.py', 'main.py'])
def test_each_start_applies_it_before_hartos_or_its_routes_are_imported(entry):
    """HARTOS's stores read their variables when they are used: the start sets them before any
    HARTOS route or integration is imported."""
    src = _source(entry)
    call = src.index('\napply_saved_models_location()')
    for reader in (r'\n\s*(from|import) integrations\b', r'\n\s*(from|import) huggingface_hub\b',
                   r'\n\s*(from|import) transformers\b', r'\n\s*(from|import) routes\b'):
        first = re.search(reader, src)
        assert first is None or first.start() > call, f'{entry}: {reader} is imported first'
