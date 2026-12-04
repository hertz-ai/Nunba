"""The read-aloud route tells the model lifecycle where its voice spoke, as
the voice itself said it, and says nothing when the voice has not said.

WHAT WENT WRONG (hartos-84, reviewing HARTOS 521896865)
  POST /tts/synthesize (the desktop's kids games through GameSounds.speakText,
  and LightYourHART.js) told the orchestrator, after each line,
      device = 'gpu' if getattr(engine, '_prefer_gpu', False) else 'cpu'
  That is a guess, and a second writer of the same field: HARTOS 521896865
  has gpu_worker report each voice's real device once per worker start, and
  the lifecycle's one keep rule (_kept_through_idle) reads it.  The engine
  has no '_prefer_gpu' (its setting is 'prefer_gpu'), so the guess always
  said 'cpu': a voice on the GPU was recorded as on the CPU, which the keep
  rule holds through idle and through VRAM pressure.

THE RULE
  The route passes on TTSEngine.speaks_on(backend), the word the loaded voice
  said of the line it spoke: 'cuda' or 'cpu', as torch names it.  HARTOS
  notify_loaded is the one place 'cuda' becomes the catalog's 'gpu' (rv_5218).
  None (not loaded, has not said): no report at all.  The audio is returned
  either way.

Real: the route, TTSEngine.speaks_on over an engine made with __new__ (no
voice loaded), the HARTOS normalizer's rule pass, HARTOS ModelOrchestrator
and ModelLifecycleManager.
Faked: synthesis (writes a short WAV); the catalog is one row in tmp_path and
the lifecycle manager a fresh one, so nothing real is read or written.
"""
import os
import sys
import wave

import pytest
from flask import Flask

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from integrations.channels.media import tts_text_normalizer as tn  # noqa: E402

import models.orchestrator as orchestrator_module  # noqa: E402
import routes.chatbot_routes as cr  # noqa: E402
from models.catalog import ModelType  # noqa: E402
from tts.tts_engine import TTSEngine  # noqa: E402

VOICE = 'mms_tts'
ROW = 'tts-mms-tts'


class _Voice:
    """A loaded voice: only what speaks_on reads."""

    def __init__(self, spoke_on):
        self.spoke_on = spoke_on


class _VoiceThatHasNotSaid:
    """A loaded voice with no spoke_on at all."""


class _BrokenOrchestrator:
    def notify_loaded(self, *a, **k):
        raise RuntimeError('catalog gone')


def _engine(voice, prefer_gpu):
    eng = TTSEngine.__new__(TTSEngine)
    eng.prefer_gpu = prefer_gpu
    eng._active_backend = VOICE
    if voice is not None:
        eng._backends[VOICE] = voice
    return eng


@pytest.fixture
def wav(tmp_path):
    path = tmp_path / 'line.wav'
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(22050)
        w.writeframes(b'\x00\x01' * 2205)
    return str(path)


@pytest.fixture
def books(monkeypatch, tmp_path):
    """The real orchestrator over a catalog holding the voice's row, and a
    fresh lifecycle manager.  ``told`` lists each notify_loaded the route
    made; ``device()`` is where the lifecycle record says the voice sits."""
    from integrations.service_tools import model_lifecycle as ml
    from integrations.service_tools.model_catalog import (
        ModelCatalog,
        ModelEntry,
    )
    from integrations.service_tools.model_orchestrator import ModelOrchestrator
    mgr = ml.ModelLifecycleManager()
    mgr._models.clear()
    mgr._persisted_hints.clear()
    monkeypatch.setattr(mgr, '_do_unload', lambda name: None)
    monkeypatch.setattr(mgr, '_persist_state_to_disk', lambda **kw: None)
    monkeypatch.setattr(ml, '_lifecycle_manager', mgr)
    cat = ModelCatalog(catalog_path=str(tmp_path / 'catalog.json'))
    cat.register(ModelEntry(id=ROW, name='MMS-TTS', model_type='tts',
                            idle_timeout_s=300.0, downloaded=True),
                 persist=False)
    orch = ModelOrchestrator(cat)
    told = []
    real = orch.notify_loaded

    def notify_loaded(model_type, model_name, device='gpu', vram_gb=0):
        told.append((model_type, model_name, device))
        return real(model_type, model_name, device=device, vram_gb=vram_gb)
    monkeypatch.setattr(orch, 'notify_loaded', notify_loaded)
    monkeypatch.setattr(orchestrator_module, 'get_orchestrator', lambda: orch)

    def device():
        with mgr._lock:
            state = mgr._models.get(ROW)
            return state.device.value if state is not None else None
    return type('Books', (), {'told': told, 'device': staticmethod(device),
                              'catalog': cat})


@pytest.fixture
def client(tmp_path, monkeypatch, wav):
    monkeypatch.setenv('HEVOLVE_CACHE_DIR', str(tmp_path / 'norm'))
    monkeypatch.setattr(tn, '_llm_normalize', lambda *a, **k: None)
    monkeypatch.setattr(cr, 'TTS_AVAILABLE', True)
    monkeypatch.setattr(cr, 'synthesize_text', lambda *a, **k: wav,
                        raising=False)
    app = Flask(__name__)
    app.route('/tts/synthesize', methods=['POST'])(cr.tts_synthesize)
    with app.test_client() as c:
        yield c


def _say(client):
    return client.post('/tts/synthesize',
                       json={'text': 'Hello there', 'language': 'en'})


@pytest.mark.parametrize('spoke_on, prefer_gpu, recorded', [
    ('cuda', False, 'gpu'),   # a GPU voice while the engine does not prefer it
    ('cpu', True, 'cpu'),     # a CPU voice while the engine prefers the GPU
])
def test_the_lifecycle_records_the_device_the_voice_spoke_on(
        client, books, monkeypatch, spoke_on, prefer_gpu, recorded):
    monkeypatch.setattr(cr, 'get_tts_engine',
                        lambda: _engine(_Voice(spoke_on), prefer_gpu))
    resp = _say(client)
    assert resp.status_code == 200
    assert books.told == [(ModelType.TTS, VOICE, spoke_on)], (
        "the route passes on the voice's own word, no guess")
    assert books.device() == recorded
    assert books.catalog.get(ROW).device == recorded


@pytest.mark.parametrize('voice', [
    _VoiceThatHasNotSaid(),   # no spoke_on
    _Voice(None),             # a worker that has not answered yet
    None,                     # the active voice is not loaded
], ids=['no_spoke_on', 'spoke_on_none', 'not_loaded'])
def test_a_voice_that_has_not_said_where_it_runs_is_not_reported(
        client, books, monkeypatch, voice):
    monkeypatch.setattr(cr, 'get_tts_engine',
                        lambda: _engine(voice, prefer_gpu=True))
    resp = _say(client)
    assert resp.status_code == 200
    assert books.told == []
    assert books.device() is None


@pytest.mark.parametrize('fails', [False, True],
                         ids=['report_taken', 'report_fails'])
def test_the_route_still_returns_the_audio(client, books, monkeypatch, wav,
                                           fails):
    if fails:
        monkeypatch.setattr(orchestrator_module, 'get_orchestrator',
                            lambda: _BrokenOrchestrator())
    monkeypatch.setattr(cr, 'get_tts_engine',
                        lambda: _engine(_Voice('cpu'), prefer_gpu=True))
    resp = _say(client)
    assert resp.status_code == 200
    assert resp.mimetype == 'audio/wav'
    with open(wav, 'rb') as f:
        assert resp.data == f.read()
    assert books.device() == (None if fails else 'cpu')
