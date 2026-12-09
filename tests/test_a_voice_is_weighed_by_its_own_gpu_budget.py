"""The ladder's GPU filter weighs each voice by the budget vram_manager keeps for
it (#225).

The filter (tts_engine._filter_ladder_by_vram_budget, _remember_vram_skips) built
each voice's key as 'tts_' + its registry id.  For F5 that is 'tts_f5_tts' and
for NeuTTS Air 'tts_neutts_air'; vram_manager keeps them as 'tts_f5' and
'tts_neutts', the engine registry's vram_key (TTSEngine._get_vram_tool_name).
Neither was ever found, so both counted as "unknown, assume it fits": live
8 Dec 22:54 with 1.7 GB free the English pick named every GPU voice it passed
over for want of room except F5, which needs 2.5 GB.

The rig is the one in test_tts_cpu_capable_engine_speaks_without_vram.py.

    python -m pytest tests/test_a_voice_is_weighed_by_its_own_gpu_budget.py -q
"""
import sys

from tests.test_tts_cpu_capable_engine_speaks_without_vram import rig  # noqa: F401  (fixture)


def _budgets(monkeypatch):
    """vram_manager's own rows for F5 and NeuTTS Air (vram_manager.VRAM_BUDGETS)."""
    budgets = sys.modules['integrations.service_tools.vram_manager'].VRAM_BUDGETS
    monkeypatch.setitem(budgets, 'tts_f5', (2.5, 1.3))
    monkeypatch.setitem(budgets, 'tts_neutts', (0.7, 0.4))


def test_f5_is_left_out_when_the_gpu_lacks_its_room_and_is_named_for_it(rig, monkeypatch):
    """1.7 GB free, F5 needs 2.5 GB: it is not on the ladder, and the pick's
    "passed over" line can say why."""
    mod = rig.mod
    _budgets(monkeypatch)
    monkeypatch.setattr(mod, '_VRAM_SKIPS', {})
    rig.vram.free = 1.7
    ladder = mod._filter_ladder_by_vram_budget([mod.BACKEND_F5, mod.BACKEND_PIPER])
    assert ladder == [mod.BACKEND_PIPER]
    assert mod._VRAM_SKIPS[mod.BACKEND_F5] == (1.7, 2.5)


def test_f5_stays_when_its_room_is_free(rig, monkeypatch):
    mod = rig.mod
    _budgets(monkeypatch)
    rig.vram.free = 3.0
    assert mod._filter_ladder_by_vram_budget([mod.BACKEND_F5, mod.BACKEND_PIPER]) == [
        mod.BACKEND_F5, mod.BACKEND_PIPER]


def test_neutts_without_its_gpu_room_goes_after_the_voices_that_run_as_they_are(rig, monkeypatch):
    """0.5 GB free, NeuTTS Air needs 0.7 GB on the GPU: it can still run on the
    CPU, so it stays, but after Piper, as every voice that only fits by running
    on the CPU does."""
    mod = rig.mod
    _budgets(monkeypatch)
    rig.vram.free = 0.5
    assert mod._filter_ladder_by_vram_budget([mod.BACKEND_NEUTTS_AIR, mod.BACKEND_PIPER]) == [
        mod.BACKEND_PIPER, mod.BACKEND_NEUTTS_AIR]
