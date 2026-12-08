"""A speech row is "validated" only when its own runner turned speech into text.

Model Management's "Browse Hugging Face" install (main.py hub/install) registers
a speech-recognition row, downloads it through STTLoader.download, then marks it
``install_validated`` and announces it to the hive when STTLoader.validate
passes.  Read on 2026-12-08 (design hf_any_model_1208 step B, review.md MUST 7,
review2.md): download answered True for any row that is not a Whisper size, and
validate always transcribed through Whisper, whatever the row.  So installing
IndicConformer, which nothing on this computer can run, ended "Downloaded +
validated" with nothing on disk and was announced.

What runs a speech row today: an engine whisper_tool drives.  The row says
which in its backend, as whisper_tool writes it ('faster_whisper' or
'sherpa_onnx', names in whisper_tool.STT_ENGINE_IMPORTS), and STTLoader reads
the row, not whisper_tool's id maps (owner 2026-12-08: "whisper is not the only
STT").  hub/install writes 'torch', so its row has no runner.  Sherpa rows keep
their fetch on first use (review2).  The no-runner refusal comes before the
check's soft pass for a missing voice, so that soft pass only ever reaches a
row that runs here (tests/test_model_orchestrator.py pins it).

Nothing here loads a model, downloads, or speaks: the voice and the ear are
fakes, and every installer STTLoader.download can start is a recording stand-in.
"""
from __future__ import annotations

import contextlib
import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from integrations.service_tools.whisper_tool import (
    _CATALOG_ID_TO_FASTER_WHISPER_SIZE,
    _CATALOG_ID_TO_SHERPA,
)

from models.orchestrator import STTLoader

#: The repo that started this (gated "auto", pipeline automatic-speech-recognition,
#: ships its own code).  Its hub/install row id is "stt-" + the repo name.
HUB_REPO = 'ai4bharat/indic-conformer-600m-multilingual'
HUB_ROW_ID = 'stt-indic-conformer-600m-multilingual'

WHISPER_ROW = 'stt-faster-whisper-small'
SHERPA_ROW = 'stt-sherpa-whisper-small'


# ── fakes ──────────────────────────────────────────────────────────────────

class _Voice:
    """A TTS engine that writes a small file for any phrase and remembers what
    it was asked to say, in which language."""

    def __init__(self):
        self.said = []

    def synthesize(self, text, output_path, language=None, **kw):
        self.said.append((text, language))
        with open(output_path, 'wb') as f:
            f.write(b'RIFF\x00\x00\x00\x00WAVE')
        return output_path


class _Ear:
    """whisper_transcribe's stand-in: hears exactly what the voice last said."""

    def __init__(self, voice):
        self.voice = voice
        self.heard = []

    def __call__(self, audio_path, language=None, person=None):
        self.heard.append(language)
        text = self.voice.said[-1][0] if self.voice.said else ''
        return json.dumps({'text': text, 'language': language})


@contextlib.contextmanager
def _voice_and_ear():
    voice = _Voice()
    ear = _Ear(voice)
    with patch('tts.tts_engine.get_tts_engine', return_value=voice), \
         patch('integrations.service_tools.whisper_tool.whisper_transcribe',
               side_effect=ear):
        yield voice, ear


@contextlib.contextmanager
def _installers():
    """Every install STTLoader.download can start, recorded and never run.  The
    box looks like one with an NVIDIA card, no CUDA torch and no faster-whisper,
    so each install would be reached if the row asked for it."""
    import importlib.util
    real_find_spec = importlib.util.find_spec

    def find_spec(name, *a, **kw):
        if name == 'faster_whisper':
            return None
        return real_find_spec(name, *a, **kw)

    with patch('tts.package_installer.has_nvidia_gpu', return_value=True), \
         patch('tts.package_installer.is_cuda_torch', return_value=False), \
         patch('tts.package_installer.install_gpu_torch',
               return_value=(True, 'ok')) as torch_install, \
         patch('importlib.util.find_spec', side_effect=find_spec), \
         patch('subprocess.run',
               return_value=MagicMock(returncode=0, stderr='')) as pip, \
         patch('integrations.service_tools.whisper_tool.fetch_faster_whisper',
               return_value=True) as fetch:
        yield SimpleNamespace(torch=torch_install, pip=pip, fetch=fetch)


# ── rows, as their writers make them ───────────────────────────────────────

@pytest.fixture
def catalog(tmp_path):
    """A catalog in this test's folder holding the STT rows whisper_tool writes."""
    from integrations.service_tools.model_catalog import ModelCatalog
    from integrations.service_tools.whisper_tool import populate_stt_catalog
    cat = ModelCatalog(catalog_path=str(tmp_path / 'model_catalog.json'))
    populate_stt_catalog(cat)
    return cat


def _hub_row():
    """The row hub/install writes for HUB_REPO with languages ['ta', 'en']
    (main.py admin_models_hub_install, entry_dict)."""
    from integrations.service_tools.model_catalog import ModelEntry
    return ModelEntry.from_dict({
        'id': HUB_ROW_ID, 'name': HUB_REPO.rsplit('/', 1)[-1],
        'model_type': 'stt', 'repo_id': HUB_REPO, 'backend': 'torch',
        'files': {}, 'disk_gb': 0.0, 'enabled': True, 'purposes': [],
        'languages': ['ta', 'en'], 'language_priority': {'ta': 0, 'en': 1},
        'capabilities': {'install_validated': False}, 'source': 'hub-install',
    })


# ── 1. The hub/install of a repo nothing here runs ─────────────────────────

@pytest.fixture(scope='module')
def client():
    """The real Nunba Flask app (importing main.py takes a few seconds)."""
    from main import app
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def test_a_hub_installed_speech_model_nothing_here_runs_is_not_validated_or_announced(
        client, tmp_path):
    """The whole route: register, the background download, load, validate,
    install_validated, the hive announce.  The route's catalog and orchestrator
    are this test's own; its background step is held and run here, after the
    request, with the fakes in place."""
    from integrations.service_tools.model_catalog import ModelCatalog
    from integrations.service_tools.model_orchestrator import ModelOrchestrator

    import main

    cat = ModelCatalog(catalog_path=str(tmp_path / 'model_catalog.json'))
    orch = ModelOrchestrator(catalog=cat)
    orch.register_loader('stt', STTLoader())
    # hub/install needs only "the row came up" from load; STTLoader.load is
    # not what this step changes.
    orch.load = lambda model_id: cat.get(model_id)
    orch._get_compute_state = lambda: {
        'gpu_available': False, 'gpu_type': 'none', 'vram_total_gb': 0.0,
        'vram_free_gb': 0.0, 'ram_free_gb': 4.0, 'allocations': {}}

    held = []
    real_thread = threading.Thread

    class _HeldThread(real_thread):
        def start(self):
            if self.name.startswith('hub-dl-'):
                held.append(self._target)
                return
            super().start()

    with patch('models.catalog.get_catalog', return_value=cat), \
         patch('models.orchestrator.get_orchestrator', return_value=orch), \
         patch('huggingface_hub.list_repo_files',
               return_value=['README.md', 'config.json', 'model.safetensors']), \
         patch('threading.Thread', _HeldThread):
        resp = client.post('/api/admin/models/hub/install', json={
            'hf_id': HUB_REPO, 'category': 'stt', 'languages': ['ta', 'en'],
            'confirm_unverified': True})
    assert resp.status_code == 200, resp.get_json()
    model_id = resp.get_json()['model_id']
    assert model_id == HUB_ROW_ID
    assert len(held) == 1, 'the install started no background step'

    with patch('models.catalog.get_catalog', return_value=cat), \
         patch('integrations.service_tools.model_mesh.announce_model_available') as announce, \
         _installers() as installs, _voice_and_ear() as (voice, ear):
        held[0]()

    row = cat.get(model_id)
    progress = main._download_progress[model_id]
    outcome = {
        'downloaded': row.downloaded,
        'install_validated': row.capabilities.get('install_validated'),
        'progress says validated': progress.get('validated'),
        'announced to the hive': announce.called,
        'check phrase spoken': bool(voice.said),
        'transcribed by Whisper': bool(ear.heard),
        'CUDA torch installed': installs.torch.called,
        'pip run': installs.pip.called,
        'weights fetched': installs.fetch.called,
    }
    assert outcome == dict.fromkeys(outcome, False), outcome
    assert 'no runner' in progress.get('validate_reason', ''), progress


# ── 2. STTLoader.download and validate for a row in neither map ────────────

def test_a_row_nothing_here_runs_is_not_downloaded_and_installs_nothing():
    with _installers() as installs:
        assert STTLoader().download(_hub_row()) is False
    installs.torch.assert_not_called()
    installs.pip.assert_not_called()
    installs.fetch.assert_not_called()


def test_a_row_nothing_here_runs_is_not_validated_and_nothing_is_spoken():
    with _voice_and_ear() as (voice, ear):
        ok, reason = STTLoader().validate(_hub_row())
    assert ok is False, reason
    assert 'no runner' in reason
    assert voice.said == [] and ear.heard == []


def _whisper_id_named_torch(catalog):
    """WHISPER_ROW as whisper_tool writes it, but naming the runtime family
    'torch' instead of its engine: the row's backend decides, not its id."""
    from integrations.service_tools.model_catalog import ModelEntry
    return ModelEntry.from_dict({**catalog.get(WHISPER_ROW).to_dict(), 'backend': 'torch'})


def test_a_whisper_id_on_a_row_naming_no_engine_here_is_not_downloaded(catalog):
    with _installers() as installs:
        assert STTLoader().download(_whisper_id_named_torch(catalog)) is False
    installs.torch.assert_not_called()
    installs.pip.assert_not_called()
    installs.fetch.assert_not_called()


def test_a_whisper_id_on_a_row_naming_no_engine_here_is_not_validated(catalog):
    with _voice_and_ear() as (voice, ear):
        ok, reason = STTLoader().validate(_whisper_id_named_torch(catalog))
    assert ok is False, reason
    assert 'no runner' in reason
    assert voice.said == [] and ear.heard == []


def test_a_hand_written_row_naming_an_engine_with_an_unknown_id_is_not_downloaded():
    """POST /api/admin/models can write any backend.  A row that names an
    engine whisper_tool runs but whose id is neither a faster-whisper size nor
    a sherpa model has nothing to fetch, and is not downloaded, as before the
    backend check.  It is refused before anything is installed, as the check
    by id refused it: no CUDA torch, no pip, for a row that then fetches
    nothing."""
    from integrations.service_tools.model_catalog import ModelEntry
    row = ModelEntry.from_dict({**_hub_row().to_dict(), 'backend': 'faster_whisper'})
    with _installers() as installs:
        assert STTLoader().download(row) is False
    installs.torch.assert_not_called()
    installs.pip.assert_not_called()
    installs.fetch.assert_not_called()


# ── 3. Whisper and sherpa rows behave as before ────────────────────────────

def test_a_whisper_row_still_installs_its_engine_and_fetches_its_own_size(catalog):
    with _installers() as installs:
        assert STTLoader().download(catalog.get(WHISPER_ROW)) is True
    installs.torch.assert_called_once()
    installs.pip.assert_called_once()
    installs.fetch.assert_called_once_with('small')


def test_a_sherpa_row_is_still_fetched_on_first_use_not_here(catalog):
    with _installers() as installs:
        assert STTLoader().download(catalog.get(SHERPA_ROW)) is True
    installs.torch.assert_not_called()
    installs.fetch.assert_not_called()


@pytest.mark.parametrize('row_id', sorted(
    {**_CATALOG_ID_TO_FASTER_WHISPER_SIZE, **_CATALOG_ID_TO_SHERPA}))
def test_every_whisper_and_sherpa_row_still_validates_with_the_english_check(
        row_id, catalog):
    """The catalog's own rows say 'multilingual' or 'en', so the check stays
    the English greeting, spoken and heard in English, as before."""
    from core.constants import GREETINGS
    with _voice_and_ear() as (voice, ear):
        ok, reason = STTLoader().validate(catalog.get(row_id))
    assert ok is True, reason
    assert 'round-trip' in reason
    assert voice.said == [(GREETINGS['en'], 'en')]
    assert ear.heard == ['en']
