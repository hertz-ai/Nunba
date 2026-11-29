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


def test_the_caption_row_is_loaded_exactly_while_its_server_answers():
    entry = _entry('vlm-qwen08b')
    with patch('llama.llama_config.LlamaConfig', _llama()):
        with patch('integrations.vision.lightweight_backend._health_ok', return_value=True) as h:
            assert VLMLoader().is_loaded(entry) is True
        h.assert_called_once_with(f'http://127.0.0.1:{PORT}')
        with patch('integrations.vision.lightweight_backend._health_ok', return_value=False):
            assert VLMLoader().is_loaded(entry) is False
