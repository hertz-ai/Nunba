"""The chat model's place is said to the VRAM manager before its start.

Live 28 Nov 2026 19:51 IST (8 GB card): the voice warm-up asked for GPU room
six seconds before the two llama-servers started, was told 7.83 GB was free,
took 3.8 GB, and the chat model then loaded on top of it.  Nothing had said
a chat model was on its way.

Now every start says it first (and main.py says it before the boot threads),
and the end of the start closes it: a server on the GPU has booked its row,
a failed start stops holding room, a CPU start says "not on the GPU".

No server is started: LlamaConfig is built bare and _do_start_server is a
stand-in; the manager is HARTOS's real VRAMManager with a stand-in probe.
"""
import importlib
import os
import sys
import types

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# The package exports the manager instance under the module's own name.
vmod = importlib.import_module('integrations.service_tools.vram_manager')

from llama.llama_config import LlamaConfig, book_llm_vram  # noqa: E402

HELD = vmod.VRAM_BUDGETS['llm_main'][0]


@pytest.fixture
def vm(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)          # the manager's own state file
    m = vmod.VRAMManager()
    m._measured = {}
    m.get_free_vram = lambda: 7.83
    m.detect_gpu = lambda: {'cuda_available': True, 'metal_available': False}
    return m


def _config(vm, tmp_path, *, gpu=True, start=None):
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg.config = {}
    cfg.config_dir = tmp_path
    cfg.installer = types.SimpleNamespace(
        binary_supports_gpu=gpu, gpu_available='nvidia' if gpu else 'none')
    cfg._get_vram_manager = lambda: vm
    seen = {}

    def _do_start(model_preset=None, force_new_port=False):
        seen['held_during_start'] = vm.llm_reserve_gb()
        return start(vm) if start else True

    cfg._do_start_server = _do_start
    return cfg, seen


def test_said_at_boot_holds_room_before_any_start(vm, tmp_path):
    cfg, _ = _config(vm, tmp_path)
    assert vm.llm_reserve_gb() == 0.0
    cfg.say_where_the_chat_model_goes()
    assert vm.llm_reserve_gb() == HELD
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(vmod.VRAM_BUDGETS, 'a_voice', (3.8, 3.8))
        assert vm.can_fit('a_voice') is False


def test_a_gpu_start_holds_room_until_the_server_books_its_row(vm, tmp_path):
    def _start(m):
        book_llm_vram(m, 2.84)
        return True

    cfg, seen = _config(vm, tmp_path, start=_start)
    assert cfg.start_server() is True
    assert seen['held_during_start'] == HELD
    assert vm.llm_reserve_gb() == 0.0
    assert vm.get_allocations()['llm'] == 2.84


def test_a_failed_start_stops_holding_room(vm, tmp_path):
    cfg, seen = _config(vm, tmp_path, start=lambda m: False)
    assert cfg.start_server() is False
    assert seen['held_during_start'] == HELD
    assert vm.llm_reserve_gb() == 0.0
    assert vm.llm_placement() == vmod.LLM_PLACEMENT_UNKNOWN


def test_a_start_that_raises_stops_holding_room(vm, tmp_path):
    def _boom(m):
        raise RuntimeError('spawn failed')

    cfg, _ = _config(vm, tmp_path, start=_boom)
    with pytest.raises(RuntimeError):
        cfg.start_server()
    assert vm.llm_reserve_gb() == 0.0


def test_a_reused_server_that_booked_nothing_stops_holding_room(vm, tmp_path):
    """A server already on the port, not ours to size: it is up, measured
    free VRAM shows it, and holding its room as well would count it twice
    for the whole session."""
    cfg, _ = _config(vm, tmp_path, start=lambda m: True)
    assert cfg.start_server() is True
    assert vm.llm_reserve_gb() == 0.0


def test_a_cpu_start_never_holds_room(vm, tmp_path):
    cfg, seen = _config(vm, tmp_path, gpu=False)
    assert cfg.start_server() is True
    assert seen['held_during_start'] == 0.0
    assert vm.llm_placement() == vmod.LLM_PLACEMENT_NOT_ON_GPU


def test_already_running_at_boot_ends_what_boot_said(vm, tmp_path):
    cfg, _ = _config(vm, tmp_path)
    cfg.say_where_the_chat_model_goes()
    cfg._chat_model_start_ended(True)        # main.py's "already running"
    assert vm.llm_reserve_gb() == 0.0


def test_an_older_manager_without_the_calls_is_left_alone(tmp_path):
    old = types.SimpleNamespace()
    cfg, _ = _config(old, tmp_path)
    cfg._do_start_server = lambda *a, **k: True
    cfg.say_where_the_chat_model_goes()
    cfg._chat_model_start_ended(True)


# ── A voice is not unloaded for room that unloading cannot make ───────

def _swap_helps(vm, need_gb, total_gb=8.0):
    from tts.tts_engine import TTSEngine
    vm.get_total_vram = lambda: total_gb
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(vmod.VRAM_BUDGETS, 'a_voice', (need_gb, need_gb))
        return TTSEngine._a_swap_could_make_room(vm, 'a_voice')


def test_no_swap_when_the_held_room_alone_rules_the_voice_out(vm):
    """8 GB card, 4.3 GB held: 3.7 GB is all there can ever be, so a
    3.8 GB voice gains nothing from unloading another one."""
    vm.expect_llm_on_gpu()
    assert _swap_helps(vm, 3.8) is False


def test_a_swap_is_still_tried_when_it_could_help(vm):
    vm.expect_llm_on_gpu()
    assert _swap_helps(vm, 3.0) is True


def test_a_swap_is_tried_as_before_when_no_room_is_held(vm):
    assert _swap_helps(vm, 3.8) is True
    assert _swap_helps(vm, 9.0) is True      # unchanged: asked as before


def test_a_manager_that_cannot_say_is_asked_as_before():
    from tts.tts_engine import TTSEngine
    assert TTSEngine._a_swap_could_make_room(
        types.SimpleNamespace(), 'a_voice') is True


# ── The same rule through the real gate (review rv_tts2 of bd9116ab) ──

def _gate(vm, monkeypatch, need_gb, total_gb=8.0):
    """TTSEngine._vram_allows for a GPU-only voice needing ``need_gb``, with
    a lifecycle manager that records every unload it is asked for."""
    import integrations.service_tools.model_lifecycle as mlmod

    import tts.tts_engine as te
    asked = []

    class _Lifecycle:
        def request_swap(self, needed_model, **kw):
            asked.append(needed_model)
            return True

    vm.get_total_vram = lambda: total_gb
    monkeypatch.setitem(vmod.VRAM_BUDGETS, 'a_voice', (need_gb, need_gb))
    monkeypatch.setattr(vmod, 'vram_manager', vm)
    monkeypatch.setattr(mlmod, 'get_model_lifecycle_manager', _Lifecycle)
    monkeypatch.setattr(te, '_runs_on_cpu', lambda backend: False)
    engine = te.TTSEngine.__new__(te.TTSEngine)
    monkeypatch.setattr(te.TTSEngine, '_get_vram_tool_name',
                        classmethod(lambda cls, backend: 'a_voice'))
    return engine._vram_allows('some_gpu_voice'), asked


def test_the_gate_unloads_nothing_when_the_held_room_rules_the_voice_out(
        vm, monkeypatch, caplog):
    import tts.tts_engine as te
    vm.expect_llm_on_gpu()
    with caplog.at_level('INFO', logger=te.logger.name):
        allowed, asked = _gate(vm, monkeypatch, 3.8)
    assert allowed is False
    assert asked == []                      # no working voice was unloaded
    assert any('room held for the chat model' in r.getMessage()
               for r in caplog.records)


def test_the_gate_still_asks_for_an_unload_that_could_help(vm, monkeypatch):
    vm.expect_llm_on_gpu()
    vm.get_free_vram = lambda: 5.0          # 0.7 GB left beside the held room
    _, asked = _gate(vm, monkeypatch, 3.0)
    assert asked == ['a_voice']


def test_the_gate_asks_as_before_when_no_room_is_held(vm, monkeypatch):
    vm.get_free_vram = lambda: 1.0
    _, asked = _gate(vm, monkeypatch, 3.8)
    assert asked == ['a_voice']
