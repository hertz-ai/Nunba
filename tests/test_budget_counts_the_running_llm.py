"""The main LLM is never "too big" for the memory it already holds.

Owner, 2026-12-01 ~12:20 IST: "I got a message 4b is too big foir available
compute despite the fact model is already loaded why".

diagnose() budgets the main LLM against get_free_vram() alone.  The 4B that
is already serving holds its own VRAM (the ledger's 'llm' row), and with the
face, speech and caption models up the card has ~0.6 GB free, so the 4B (2777
MB) reads as too big for a ~600 MB budget and the setup card says "Selecting a
smaller model" while the 4B serves.  This is the budget half of F9 (D20,
design_build7_speech_fixes.md: "budget = free + the running llm booking");
6d332d89 landed the restart-race half only.

Rule: the main LLM's budget is the free VRAM plus the main LLM's own ledger
row.  No other model's row is added back (the TTS, the face and the caption
server keep what they hold).

    .venv/Scripts/python.exe -m pytest tests/test_budget_counts_the_running_llm.py -q -p no:cacheprovider
"""
import types
from unittest.mock import MagicMock, patch

import pytest

from llama import llama_config as lc

FOUR_B = 0          # 'Qwen3.5-4B VL (Recommended)', 2777 MB
FREE_GB = 0.6       # the card with the face, Whisper and the 0.8B up
LLM_ROW_GB = 3.4    # the 4B's own measured booking


@pytest.fixture
def vm(monkeypatch):
    from integrations.service_tools.vram_manager import vram_manager
    monkeypatch.setattr(vram_manager, 'detect_gpu', lambda *a, **k: {
        'cuda_available': True, 'metal_available': False, 'name': 'test GPU',
        'total_gb': 8.0})
    monkeypatch.setattr(vram_manager, 'get_free_vram', lambda *a, **k: FREE_GB)
    monkeypatch.setattr(vram_manager, '_allocations', {})
    return vram_manager


@pytest.fixture
def cfg(tmp_path, monkeypatch, vm):
    try:
        import models.orchestrator as mo
        monkeypatch.setattr(mo, 'get_orchestrator',
                            lambda: types.SimpleNamespace(select_best=lambda kind: None))
    except Exception:
        pass
    c = lc.LlamaConfig(config_dir=str(tmp_path))
    c.config['selected_model_index'] = FOUR_B
    c.config['server_port'] = 8082
    # The main port answers: the 4B serves (a test of a dead one says so).
    c.check_server_type = lambda port: (lc.ServerType.NUNBA_MANAGED, {'status': 'ok'})
    c.installer = MagicMock()
    c.installer.get_model_path.return_value = 'model.gguf'
    c.installer.get_mmproj_path.return_value = 'mm.gguf'
    c.installer.find_llama_server.return_value = 'llama-server.exe'
    c.installer.check_version_for_model.return_value = (True, 1, 1)
    c.installer.gpu_available = 'cuda'
    return c


def _diagnose(c, vm):
    with patch.object(c, '_get_vram_manager', return_value=vm):
        return c.diagnose()


def test_the_serving_4b_is_not_too_big_for_the_memory_it_holds(cfg, vm):
    vm._allocations['llm'] = LLM_ROW_GB
    d = _diagnose(cfg, vm)
    assert 'downgrade_model' not in d['actions'], (
        f"the 4B that holds {LLM_ROW_GB} GB was judged against {d['compute_budget_mb']} MB "
        f"of free VRAM: {d['message']!r}")
    assert d['compute_budget_mb'] >= lc.MODEL_PRESETS[FOUR_B].size_mb
    assert d['best_model_fits_compute'] is True


def test_with_nothing_loaded_a_full_card_still_picks_a_smaller_model(cfg, vm):
    cfg.check_server_type = lambda port: (lc.ServerType.NOT_RUNNING, None)
    d = _diagnose(cfg, vm)
    assert 'downgrade_model' in d['actions'], d['actions']


def test_a_dead_servers_row_is_no_room(cfg, vm):
    """Review of 5fb12e87, F1: the row is dropped only by stop_server, so a
    crashed server (or one another process started) leaves it.  nvidia-smi
    already counts that memory as free; the row must not be added again."""
    cfg.check_server_type = lambda port: (lc.ServerType.NOT_RUNNING, None)
    vm._allocations['llm'] = LLM_ROW_GB
    d = _diagnose(cfg, vm)
    assert d['llm_room_gb'] == pytest.approx(FREE_GB), d['llm_room_gb']
    assert d['compute_budget_mb'] == int(FREE_GB * 1024)
    assert 'downgrade_model' in d['actions'], d['actions']


def test_the_serving_4b_does_not_read_the_gpu_as_occupied(cfg, vm, tmp_path):
    """The sibling: "GPU is occupied by another model. Starting ... in CPU
    mode" when the other model is the 4B itself."""
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    (bin_dir / 'ggml-cuda.dll').write_bytes(b'')
    cfg.installer.find_llama_server.return_value = str(bin_dir / 'llama-server.exe')
    vm._allocations['llm'] = LLM_ROW_GB
    d = _diagnose(cfg, vm)
    assert d['gpu_occupied'] is False, d
    assert 'start_cpu' not in d['actions'] and d['run_mode'] == 'gpu', d['actions']
    assert d['gpu_free_gb'] == pytest.approx(FREE_GB), 'the shown free figure stays the real one'


def test_the_room_reader_adds_the_main_llms_row_only():
    ledger = types.SimpleNamespace(_allocations={'llm': 3.4, 'tts': 2.0, 'avatar': 1.0},
                                   get_free_vram=lambda: 0.6)
    ledger.get_allocations = lambda: dict(ledger._allocations)
    assert lc.main_llm_room_gb(ledger, serving=True) == pytest.approx(4.0)
    assert lc.main_llm_room_gb(ledger, serving=False) == pytest.approx(0.6)
    ledger._allocations = {'tts': 2.0}
    assert lc.main_llm_room_gb(ledger, serving=True) == pytest.approx(0.6)


def test_another_models_booking_is_not_counted_as_room_for_the_llm(cfg, vm):
    vm._allocations['tts'] = LLM_ROW_GB
    vm._allocations['avatar'] = 2.0
    d = _diagnose(cfg, vm)
    assert 'downgrade_model' in d['actions'], (
        'the voice and the face keep what they hold; only the main LLM\'s own row '
        f"is its room: {d['compute_budget_mb']} MB")
