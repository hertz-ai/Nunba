"""The vlm-qwen08b catalog row IS the 0.8B caption server.

Measured 2026-11-29 15:57 IST: an unload of vlm-qwen08b stopped the camera
pipeline (VisionService) and left :8081 serving, so a swap of that row freed
no GPU memory (design face_pauses_captions_on_8gb, review rv_facecap).  The
row's load and unload now start and stop the server, it is loaded exactly
while the server answers, and every other vlm row keeps VisionService.

    python -m pytest tests/test_caption_row_is_the_caption_server.py -q
"""
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

_NUNBA = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _NUNBA not in sys.path:
    sys.path.insert(0, _NUNBA)
# The one rule for where HARTOS is (tests/hartos_root.py).
from tests.hartos_root import hartos_root  # noqa: E402

_HARTOS = hartos_root()
if _HARTOS and _HARTOS not in sys.path:
    sys.path.insert(0, _HARTOS)

from models.orchestrator import VLMLoader  # noqa: E402

PORT = 8081


def _entry(mid):
    return SimpleNamespace(id=mid, loaded=False, device=None, error=None)


def _llama(start_ok=True):
    cls = MagicMock()
    cls._caption_server_port.return_value = PORT
    cls.return_value.start_caption_server.return_value = start_ok
    return cls


def test_loading_the_caption_row_starts_the_server_and_the_camera_pipeline():
    llama, svc = _llama(), MagicMock(_running=False)
    entry = _entry('vlm-qwen08b')
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch.object(VLMLoader, '_get_service', return_value=svc):
        assert VLMLoader().load(entry, 'gpu') is True

    llama.return_value.start_caption_server.assert_called_once_with(port=PORT)
    assert svc.start.called, 'a load of the row no longer starts the camera pipeline'
    assert entry.loaded is True


def test_a_server_that_does_not_start_leaves_the_row_unloaded():
    llama, svc = _llama(start_ok=False), MagicMock(_running=False)
    entry = _entry('vlm-qwen08b')
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch.object(VLMLoader, '_get_service', return_value=svc):
        assert VLMLoader().load(entry, 'gpu') is False

    assert entry.loaded is False
    assert not svc.start.called


def test_unloading_the_caption_row_stops_the_server_not_the_camera_pipeline():
    llama, svc = _llama(), MagicMock(_running=True)
    entry = _entry('vlm-qwen08b')
    entry.loaded = True
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch.object(VLMLoader, '_get_service', return_value=svc), \
            patch('integrations.vision.lightweight_backend._health_ok', return_value=False):
        VLMLoader().unload(entry)

    llama.return_value.stop_caption_server.assert_called_once_with(port=PORT)
    assert not svc.stop.called, 'unloading the caption row stopped the camera pipeline'
    assert entry.loaded is False


def test_a_stop_that_could_not_act_leaves_the_row_loaded():
    """macOS without root cannot read the socket table, so the stop does
    nothing; the row must not read unloaded while :8081 still serves
    (review rv_capstop nit 3, the 15:57 symptom)."""
    llama, svc = _llama(), MagicMock(_running=True)
    entry = _entry('vlm-qwen08b')
    entry.loaded = True
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch.object(VLMLoader, '_get_service', return_value=svc), \
            patch('integrations.vision.lightweight_backend._health_ok', return_value=True):
        VLMLoader().unload(entry)

    assert entry.loaded is True
    assert entry.error


def test_any_other_vlm_row_still_starts_and_stops_the_camera_pipeline():
    llama, svc = _llama(), MagicMock(_running=True)
    entry = _entry('vlm-minicpm-v2')
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch.object(VLMLoader, '_get_service', return_value=svc):
        VLMLoader().unload(entry)

    assert svc.stop.called
    assert not llama.return_value.stop_caption_server.called


def _cuda_llama(serving=False):
    """A CUDA box.  Like the real installer, a fresh one says its binary has no GPU
    support until it looks for the binary (is_installed -> find_llama_server); a flag
    set here by hand hid a guard that read it before anything looked (net-diff
    review R1 of a7755205: on an 8 GB card the refusal never fired)."""
    cls = _llama()
    inst = cls.return_value
    inst.config = {'use_gpu': True}
    installer = inst.installer
    installer.binary_supports_gpu = False
    installer.gpu_available = 'cuda'

    def look_for_the_binary():
        installer.binary_supports_gpu = True
        return True
    installer.is_installed.side_effect = look_for_the_binary
    return cls


def test_no_gpu_room_is_a_refusal_not_a_start_that_squeezes_the_main_model():
    """start_caption_server has no CPU mode (-ngl 99 on CUDA): a fit of 'cpu'
    must not start it on the GPU beside the main model."""
    llama, svc = _cuda_llama(), MagicMock(_running=True)
    entry = _entry('vlm-qwen08b')
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch.object(VLMLoader, '_get_service', return_value=svc), \
            patch('integrations.vision.lightweight_backend._health_ok', return_value=False):
        assert VLMLoader().load(entry, 'cpu') is False

    assert not llama.return_value.start_caption_server.called
    assert entry.loaded is False and entry.error


def test_a_load_of_a_server_already_up_is_idempotent():
    """Owner 2026-11-29: every model load idempotent.  A serving caption server
    is reused whatever the fit says (start_caption_server answers 'already
    running' by its port probe and lock) - never refused, never a second one."""
    llama, svc = _cuda_llama(), MagicMock(_running=True)
    entry = _entry('vlm-qwen08b')
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch.object(VLMLoader, '_get_service', return_value=svc), \
            patch('integrations.vision.lightweight_backend._health_ok', return_value=True):
        assert VLMLoader().load(entry, 'cpu') is True
        assert VLMLoader().load(entry, 'gpu') is True

    assert entry.loaded is True


def _orchestrator_with_the_caption_row_loaded(tmp_path):
    from integrations.service_tools.model_catalog import ModelCatalog, ModelEntry
    from integrations.service_tools.model_orchestrator import ModelOrchestrator
    cat = ModelCatalog(catalog_path=str(tmp_path / 'catalog.json'))
    cat.register(ModelEntry(id='vlm-qwen08b', name='Qwen3.5-0.8B (caption)',
                            model_type='vlm', vram_gb=1.3), persist=False)
    cat.mark_loaded('vlm-qwen08b', device='gpu')
    orch = ModelOrchestrator(catalog=cat)
    orch.register_loader('vlm', VLMLoader())
    return orch, cat


def test_through_the_orchestrator_a_stop_that_could_not_act_keeps_the_row_loaded(tmp_path):
    """Review rv_capro F1: ModelOrchestrator.unload marked the row unloaded
    whatever the loader did.  The caption row's loader answers False while its
    server still serves, and the orchestrator keeps the row loaded."""
    orch, cat = _orchestrator_with_the_caption_row_loaded(tmp_path)
    with patch('llama.llama_config.LlamaConfig', _llama()), \
            patch('integrations.vision.lightweight_backend._health_ok', return_value=True):
        assert orch.unload('vlm-qwen08b') is False
    assert cat.get('vlm-qwen08b').loaded is True


def test_through_the_orchestrator_a_stopped_caption_server_unloads_the_row(tmp_path):
    orch, cat = _orchestrator_with_the_caption_row_loaded(tmp_path)
    llama = _llama()
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch('integrations.vision.lightweight_backend._health_ok', return_value=False):
        assert orch.unload('vlm-qwen08b') is True
    llama.return_value.stop_caption_server.assert_called_once_with(port=PORT)
    assert cat.get('vlm-qwen08b').loaded is False


def test_the_caption_row_is_loaded_exactly_while_its_server_answers():
    entry = _entry('vlm-qwen08b')
    with patch('llama.llama_config.LlamaConfig', _llama()):
        with patch('integrations.vision.lightweight_backend._health_ok', return_value=True) as h:
            assert VLMLoader().is_loaded(entry) is True
        h.assert_called_once_with(f'http://127.0.0.1:{PORT}')
        with patch('integrations.vision.lightweight_backend._health_ok', return_value=False):
            assert VLMLoader().is_loaded(entry) is False


def test_only_the_caption_row_is_one_the_lifecycle_may_unload_through_this_loader():
    """HARTOS model_lifecycle._do_unload sends a row to its loader when the loader says its unload
    stops exactly that row (design 1125 M5).  The caption row's unload stops its server on its port
    and nothing else; any other vlm row's unload stops VisionService."""
    loader = VLMLoader()
    assert loader.unload_stops_only_this_row(_entry('vlm-qwen08b')) is True
    assert loader.unload_stops_only_this_row(_entry('vlm-minicpm-v2')) is False


@pytest.mark.parametrize('still_serving', [False, True])
def test_a_lifecycle_swap_of_the_caption_row_stops_its_server_through_this_loader(
        tmp_path, monkeypatch, still_serving):
    """The real chain across both repos (review of HARTOS design 1125 M5(a), finding 3):
    ModelLifecycleManager.request_swap -> _do_unload -> this orchestrator's unload -> VLMLoader.unload
    -> LlamaConfig.stop_caption_server on the port.  A stop that could not act (the server still
    answers /health) fails the swap, takes back its queue entry and keeps the row loaded."""
    import integrations.service_tools.model_orchestrator as mo
    from integrations.service_tools.model_lifecycle import (
        ModelDevice, ModelLifecycleManager, ModelPriority, ModelState)
    orch, cat = _orchestrator_with_the_caption_row_loaded(tmp_path)
    monkeypatch.setattr(mo, '_orchestrator_instance', orch)
    mgr = ModelLifecycleManager()
    mgr._persist_state_to_disk = MagicMock()
    mgr._emit_event = MagicMock()
    mgr._get_model_capabilities = MagicMock(return_value={})
    mgr._models['vlm-qwen08b'] = ModelState(name='vlm-qwen08b', model_type='vlm',
                                            device=ModelDevice.GPU, priority=ModelPriority.EVICTABLE)
    llama = _llama()
    with patch('llama.llama_config.LlamaConfig', llama), \
            patch('integrations.vision.lightweight_backend._health_ok', return_value=still_serving):
        swapped = mgr.request_swap('video_gen-avatarforcing', evict_target='vlm-qwen08b')
    llama.return_value.stop_caption_server.assert_called_once_with(port=PORT)
    assert swapped is (not still_serving)
    assert cat.get('vlm-qwen08b').loaded is still_serving
    assert len(mgr._swap_queue) == (0 if still_serving else 1)
    assert mgr._models['vlm-qwen08b'].device == (ModelDevice.GPU if still_serving
                                                 else ModelDevice.UNLOADED)
