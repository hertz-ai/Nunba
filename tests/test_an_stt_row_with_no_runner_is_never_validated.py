"""A speech row is "validated" only when its own runner turned speech into text.

Model Management's "Browse Hugging Face" install (main.py hub/install) registers
a speech-recognition row, downloads it through STTLoader.download, then marks it
``install_validated`` and announces it to the hive when STTLoader.validate
passes.  Read on 2026-12-08 (design hf_any_model_1208 step B, review.md MUST 7,
review2.md): download answered True for any row that is not a Whisper size, and
validate always transcribed through Whisper, whatever the row.  So installing
IndicConformer, which nothing on this computer can run, ended "Downloaded +
validated" with nothing on disk and was announced.

What runs a speech row today: whisper_tool's two id maps, the faster-whisper
sizes and the sherpa-onnx models.  The live speech path picks and loads by those
two maps only (select_whisper_model, the engine chain), so a row in neither map
has no runner.  Sherpa rows keep their fetch on first use (review2).

A check that passes only because no voice was there to speak the test phrase
(the old "soft pass") proves nothing about the row, so it is not validated.

Nothing here loads a model, downloads, or speaks: the voice and the ear are
fakes, and every installer STTLoader.download can start is a recording stand-in.
"""
from __future__ import annotations

import contextlib
import json
import sys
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

    def __init__(self, fail=None, returns_nothing=False):
        self.said = []
        self.fail = fail
        self.returns_nothing = returns_nothing

    def synthesize(self, text, output_path, language=None, **kw):
        self.said.append((text, language))
        if self.fail:
            raise self.fail
        if self.returns_nothing:
            return None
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
def _voice_and_ear(voice=None, engine_error=None):
    voice = voice or _Voice()
    ear = _Ear(voice)
    engine = (patch('tts.tts_engine.get_tts_engine', side_effect=engine_error)
              if engine_error else
              patch('tts.tts_engine.get_tts_engine', return_value=voice))
    with engine, patch('integrations.service_tools.whisper_tool.whisper_transcribe',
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


# ── 3. A check no voice could speak is not a pass ──────────────────────────

@pytest.mark.parametrize('case', [
    'no TTS module', 'the TTS engine raised', 'the voice raised',
    'the voice made no audio'])
def test_a_check_no_voice_could_speak_is_not_validated(case, catalog):
    row = catalog.get(WHISPER_ROW)
    kwargs = {}
    if case == 'the TTS engine raised':
        kwargs['engine_error'] = RuntimeError('no voice engine')
    elif case == 'the voice raised':
        kwargs['voice'] = _Voice(fail=RuntimeError('piper binary missing'))
    elif case == 'the voice made no audio':
        kwargs['voice'] = _Voice(returns_nothing=True)
    with _voice_and_ear(**kwargs) as (_voice, ear):
        if case == 'no TTS module':
            with patch.dict(sys.modules, {'tts.tts_engine': None}):
                ok, reason = STTLoader().validate(row)
        else:
            ok, reason = STTLoader().validate(row)
    assert ok is False, reason
    assert 'no voice' in reason
    assert ear.heard == []


# ── 4. The check is spoken and heard in the row's own language ─────────────

def test_the_check_is_spoken_and_heard_in_the_rows_own_language(catalog):
    from core.constants import GREETINGS
    row = catalog.get(WHISPER_ROW)
    row.languages = ['ta', 'en']
    with _voice_and_ear() as (voice, ear):
        ok, reason = STTLoader().validate(row)
    assert voice.said == [(GREETINGS['ta'], 'ta')]
    assert ear.heard == ['ta']
    assert ok is True, reason


# ── 5. Whisper and sherpa rows behave as before ────────────────────────────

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
