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


class _Installer:
    """As LlamaInstaller is: what the binary supports is unknown (False)
    until it has been looked for.  Review of 66aa8fd2: a stub that started
    at True hid that the hold never came on."""

    def __init__(self, gpu):
        self._gpu = gpu
        self.binary_supports_gpu = False
        self.gpu_available = 'nvidia' if gpu else 'none'
        self.looked = 0

    def is_installed(self):
        self.looked += 1
        self.binary_supports_gpu = self._gpu
        return True


def _config(vm, tmp_path, *, gpu=True, start=None, mode='local'):
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg.config = {'llm_mode': mode}
    cfg.config_dir = tmp_path
    cfg.installer = _Installer(gpu)
    cfg._get_vram_manager = lambda: vm
    seen = {}

    def _do_start(model_preset=None, force_new_port=False):
        seen['held_during_start'] = vm.llm_reserve_gb()
        return start(vm) if start else True

    cfg._do_start_server = _do_start
    return cfg, seen


def test_a_fresh_config_on_a_gpu_machine_says_gpu(vm, tmp_path):
    """The installer has not looked for its binary yet: it is asked to."""
    cfg, _ = _config(vm, tmp_path)
    assert cfg.installer.binary_supports_gpu is False
    assert cfg.say_where_the_chat_model_goes() == 'gpu'
    assert cfg.installer.looked == 1
    assert vm.llm_reserve_gb() == HELD
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(vmod.VRAM_BUDGETS, 'a_voice', (3.8, 3.8))
        assert vm.can_fit('a_voice') is False


def test_a_gpu_start_holds_room_until_it_ends(vm, tmp_path):
    def _start(m):
        book_llm_vram(m, 2.84)
        return True

    cfg, seen = _config(vm, tmp_path, start=lambda m: True)
    assert cfg.start_server() is True
    assert seen['held_during_start'] == HELD
    assert vm.llm_reserve_gb() == 0.0
    assert vm.llm_placement() == vmod.LLM_PLACEMENT_ON_GPU

    cfg, seen = _config(vm, tmp_path, start=_start)
    assert cfg.start_server() is True
    assert vm.get_allocations()['llm'] == 2.84
    assert vm.llm_reserve_gb() == 0.0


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
    assert not vm.start_under_way('llm_main')


def test_a_start_that_waits_on_another_starter_closes_its_own_hold(vm, tmp_path):
    """Review of 66aa8fd2: the wait on another starter returned before
    anything was closed.  Here the other starter's server comes up while
    this start waits; it returns True and holds nothing after."""
    cfg, seen = _config(vm, tmp_path)
    (tmp_path / '.server_starting.lock').write_text('1')
    cfg.is_llm_available = lambda: True
    with pytest.MonkeyPatch.context() as mp:
        import llama.llama_config as lc
        mp.setattr(lc.time, 'sleep', lambda s: None)
        assert cfg.start_server() is True
    assert 'held_during_start' not in seen      # it never started one itself
    assert not vm.start_under_way('llm_main')
    assert vm.llm_reserve_gb() == 0.0
    assert vm.llm_placement() == vmod.LLM_PLACEMENT_ON_GPU


def test_boot_and_its_start_together_hold_until_boot_closes(vm, tmp_path):
    """main.py: said before any thread, then the boot thread's start, then
    the thread's own close."""
    cfg, seen = _config(vm, tmp_path)
    assert cfg.say_where_the_chat_model_goes() == 'gpu'      # boot
    assert cfg.start_server() is True                       # boot thread
    assert seen['held_during_start'] == HELD
    assert vm.llm_reserve_gb() == HELD                      # boot not closed
    cfg._chat_model_start_ended(True)                       # thread's finally
    assert vm.llm_reserve_gb() == 0.0
    assert vm.llm_placement() == vmod.LLM_PLACEMENT_ON_GPU


def test_already_running_at_boot_ends_what_boot_said(vm, tmp_path):
    cfg, _ = _config(vm, tmp_path)
    cfg.say_where_the_chat_model_goes()
    cfg._chat_model_start_ended(True)        # main.py's "already running"
    assert vm.llm_reserve_gb() == 0.0


def test_a_cpu_start_never_holds_room(vm, tmp_path):
    cfg, seen = _config(vm, tmp_path, gpu=False)
    assert cfg.start_server() is True
    assert seen['held_during_start'] == 0.0
    assert vm.llm_placement() == vmod.LLM_PLACEMENT_NOT_ON_GPU


def test_a_start_holds_room_whatever_the_chat_models_mode(vm, tmp_path):
    """Review of 479c110b: the start does not read the mode, and boot starts
    the local model whatever it is, so a node set to cloud with a model on
    disk spawns on the GPU.  The say reads what the start reads."""
    cfg, seen = _config(vm, tmp_path, mode='cloud')
    assert cfg.start_server() is True
    assert seen['held_during_start'] == HELD
    assert vm.llm_reserve_gb() == 0.0


def test_a_close_that_cannot_read_the_placement_still_closes(vm, tmp_path):
    """Review of 479c110b: reading where it landed sat inside the close's
    own try, so a failure there left the count of starts above 0 and the
    room held all session."""
    cfg, _ = _config(vm, tmp_path)
    assert cfg.say_where_the_chat_model_goes() == 'gpu'
    assert vm.llm_reserve_gb() == HELD

    def _blind():
        raise RuntimeError('installer gone')

    cfg.installer.is_installed = _blind
    cfg._chat_model_start_ended(True)
    assert vm.llm_reserve_gb() == 0.0


# ── main.py's boot block, run as written ──────────────────────────────

def _boot_block(cfg_factory, platform_init, env=None):
    """Execute main.py's own boot say/close source (the three functions and
    the module lines after them) with stand-ins for what they reach."""
    import ast
    import logging
    import os
    import threading

    src_path = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), 'main.py')
    with open(src_path, encoding='utf-8') as fh:
        src = fh.read()
    tree = ast.parse(src)
    wanted = ('_say_chat_model_boot', '_close_chat_model_boot',
              '_platform_init_then_close_boot')
    body = tree.body
    first = next(i for i, n in enumerate(body)
                 if isinstance(n, ast.FunctionDef) and n.name == wanted[0])
    last = next(i for i, n in enumerate(body)
                if isinstance(n, ast.Try) and i > first
                and '_platform_init_then_close_boot' in ast.unparse(n))
    block = ast.Module(body=body[first:last + 1], type_ignores=[])
    names = [n.name for n in block.body if isinstance(n, ast.FunctionDef)]
    assert names == list(wanted), names

    order = []

    class _Thread:
        def __init__(self, target=None, daemon=None, name=None):
            self.target = target

        def start(self):
            order.append('thread')
            self.target()

    fake_threading = types.SimpleNamespace(Thread=_Thread,
                                           Lock=threading.Lock)
    fake_os = types.SimpleNamespace(environ=dict(env or {}))
    module = types.ModuleType('llama.llama_config')

    def _factory():
        order.append('config')
        return cfg_factory()

    module.LlamaConfig = _factory
    ns = {'os': fake_os, 'logging': logging, 'threading': fake_threading,
          '_deferred_platform_init': lambda: platform_init(ns)}
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(sys.modules, 'llama.llama_config', module)
        exec(compile(block, src_path, 'exec'), ns)
    return ns, order


def test_boot_says_it_before_the_platform_thread_starts(vm, tmp_path):
    cfg, _ = _config(vm, tmp_path)
    held_when_the_thread_ran = []
    ns, order = _boot_block(
        lambda: cfg,
        lambda ns: held_when_the_thread_ran.append(vm.llm_reserve_gb()))
    assert order.index('config') < order.index('thread')
    assert held_when_the_thread_ran == [HELD]
    # The platform thread handed nothing over, so its end closed the say.
    assert vm.llm_reserve_gb() == 0.0


def test_boots_close_builds_no_config_and_closes_once(vm, tmp_path):
    cfg, _ = _config(vm, tmp_path)
    built = []

    def _factory():
        built.append(1)
        if len(built) > 1:
            raise RuntimeError('config cannot be built any more')
        return cfg

    def _init(ns):
        ns['_chat_model_boot']['handed_over'] = True

    ns, _ = _boot_block(_factory, _init)
    assert vm.llm_reserve_gb() == HELD          # handed over, still owed
    vm.llm_start_began(mode='gpu')             # a second start under way
    ns['_close_chat_model_boot'](False)
    ns['_close_chat_model_boot'](False)         # a second close is nothing
    assert built == [1]
    assert vm.llm_reserve_gb() == HELD          # the other start still holds
    vm.llm_start_ended(False)
    assert vm.llm_reserve_gb() == 0.0


def test_a_boot_close_whose_config_fails_still_tells_the_manager(vm, tmp_path):
    """rv_stt3 on 888b61c0: a failed close left (4.3 held, 1 start,
    pending) for the session."""
    cfg, _ = _config(vm, tmp_path)

    def _init(ns):
        ns['_chat_model_boot']['handed_over'] = True

    ns, _ = _boot_block(lambda: cfg, _init)
    assert vm.llm_reserve_gb() == HELD

    def _broken(served, mode=None):
        raise RuntimeError('config gone')

    cfg._chat_model_start_ended = _broken
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(vmod, 'vram_manager', vm, raising=False)
        ns['_close_chat_model_boot'](True)
    assert vm.llm_reserve_gb() == 0.0


def test_boot_says_nothing_when_no_chat_model_boots(vm, tmp_path):
    cfg, _ = _config(vm, tmp_path)
    ns, order = _boot_block(lambda: cfg, lambda ns: None,
                            env={'HEVOLVE_EAGER_LLM': '0'})
    assert 'config' not in order
    assert ns['_chat_model_boot']['owed'] is False
    assert vm.llm_reserve_gb() == 0.0


def test_an_older_manager_without_the_calls_is_left_alone(tmp_path):
    old = types.SimpleNamespace()
    cfg, _ = _config(old, tmp_path)
    cfg._do_start_server = lambda *a, **k: True
    assert cfg.say_where_the_chat_model_goes() is None
    cfg._chat_model_start_ended(True)
    assert cfg.start_server() is True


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
    vm.llm_start_began(mode='gpu')
    assert _swap_helps(vm, 3.8) is False


def test_a_swap_is_still_tried_when_it_could_help(vm):
    vm.llm_start_began(mode='gpu')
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
    vm.llm_start_began(mode='gpu')
    with caplog.at_level('INFO', logger=te.logger.name):
        allowed, asked = _gate(vm, monkeypatch, 3.8)
    assert allowed is False
    assert asked == []                      # no working voice was unloaded
    assert any('room held for the chat model' in r.getMessage()
               for r in caplog.records)


def test_the_gate_still_asks_for_an_unload_that_could_help(vm, monkeypatch):
    vm.llm_start_began(mode='gpu')
    vm.get_free_vram = lambda: 5.0          # 0.7 GB left beside the held room
    _, asked = _gate(vm, monkeypatch, 3.0)
    assert asked == ['a_voice']


def test_the_gate_asks_as_before_when_no_room_is_held(vm, monkeypatch):
    vm.get_free_vram = lambda: 1.0
    _, asked = _gate(vm, monkeypatch, 3.8)
    assert asked == ['a_voice']


def test_the_gate_reads_the_whole_room_while_the_chat_model_loads(vm):
    """#215 (verdict R2 on hevolve-66e6's #333): from its spawn, the room
    held for the chat model is only what is not on the card yet (5 Dec
    12:06:10 IST: 1.46 of 4.3 GB, with 7.83 GB free at the spawn and 4.99
    now).  The gate asks whether unloading could EVER make room beside the
    chat model, so it reads the whole room: a 3.8 GB voice on the 8 GB card
    is still not worth an unload.  Red with the gate on llm_reserve_gb."""
    vm.llm_start_began(mode='gpu')
    vm.llm_spawn_began(7.83)
    vm.get_free_vram = lambda: 4.99
    assert vm.llm_reserve_gb() < HELD
    assert _swap_helps(vm, 3.8) is False
