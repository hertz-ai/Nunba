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

_NUNBA = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _NUNBA not in sys.path:
    sys.path.insert(0, _NUNBA)
_HARTOS = os.path.normpath(os.path.join(_NUNBA, '..', 'HARTOS'))
if os.path.isdir(_HARTOS) and _HARTOS not in sys.path:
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
    cls = _llama()
    inst = cls.return_value
    inst.config = {'use_gpu': True}
    inst.installer.binary_supports_gpu = True
    inst.installer.gpu_available = 'cuda'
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


def test_boot_starts_the_caption_server_through_the_orchestrator_after_the_main_model():
    """The boot pre-start goes through orch.load('vlm-qwen08b') (the row's fit
    and loader), and where the draft gate says no it runs once the main model
    is up - not only on the camera's first frame (#16: lang=ta, tts=None gated
    it off and no frame came, so the 0.8B never started)."""
    src = open(os.path.join(_NUNBA, 'main.py'), encoding='utf-8').read()
    assert "orch.load('vlm-qwen08b')" in src
    assert '_caption_after_main = (not _boot_draft)' in src
    assert 'if _served and _caption_after_main:' in src


def test_the_caption_row_is_loaded_exactly_while_its_server_answers():
    entry = _entry('vlm-qwen08b')
    with patch('llama.llama_config.LlamaConfig', _llama()):
        with patch('integrations.vision.lightweight_backend._health_ok', return_value=True) as h:
            assert VLMLoader().is_loaded(entry) is True
        h.assert_called_once_with(f'http://127.0.0.1:{PORT}')
        with patch('integrations.vision.lightweight_backend._health_ok', return_value=False):
            assert VLMLoader().is_loaded(entry) is False
