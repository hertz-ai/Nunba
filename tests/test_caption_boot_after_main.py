"""The 0.8B caption server's boot start (main.py _deferred_platform_init), run.

Build #16 booted with no 0.8B: the draft gate said main-only (lang=ta,
tts=None) and no camera frame came.  Now the boot start goes through
orch.load('vlm-qwen08b'), and where the draft gate says no it runs right after
the main model is up.  Review rv_capro F3: the first test of this only read
main.py's text; these run the REAL nested functions (_boot_caption_server,
_boot_main_server), lifted out of main.py with ast as
test_chat_model_room_is_said_before_its_start.py lifts its boot block, with
stand-ins for the orchestrator, LlamaConfig and threads.  Nothing starts.
"""
import ast
import logging
import os
import sys
import types

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
MAIN = os.path.join(PROJECT_ROOT, 'main.py')


def _nested(name):
    """The source of the function `name` defined inside _deferred_platform_init."""
    tree = ast.parse(open(MAIN, encoding='utf-8').read())
    outer = next(n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name == '_deferred_platform_init')
    fn = next(n for n in ast.walk(outer)
              if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.Module(body=[fn], type_ignores=[])


class _Thread:
    """Runs its target at start(), recording the thread's name."""
    started = []

    def __init__(self, target=None, daemon=None, name=None):
        self.target, self.name = target, name

    def start(self):
        _Thread.started.append(self.name)
        self.target()


def _run(name, ns):
    exec(compile(_nested(name), MAIN, 'exec'), ns)
    return ns[name]


@pytest.fixture(autouse=True)
def _reset():
    _Thread.started = []


def _orch_module(load):
    mod = types.ModuleType('integrations.service_tools.model_orchestrator')
    mod.get_orchestrator = lambda: types.SimpleNamespace(load=load)
    return mod


def test_the_boot_start_goes_through_the_orchestrators_caption_row(monkeypatch):
    asked = []
    loaded = types.SimpleNamespace(loaded=True)
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.model_orchestrator',
                        _orch_module(lambda mid: asked.append(mid) or loaded))
    ns = {'os': os, 'logging': logging}
    _run('_boot_caption_server', ns)()
    assert asked == ['vlm-qwen08b']


def test_no_room_starts_nothing_and_no_raw_start_runs_behind_it(monkeypatch):
    """A refusal by the fit (load() answers None) is respected: the raw start is
    only for a node with no orchestrator at all."""
    raw = []
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.model_orchestrator',
                        _orch_module(lambda mid: None))
    llama = types.ModuleType('llama.llama_config')
    llama.LlamaConfig = lambda: types.SimpleNamespace(
        start_caption_server=lambda port: raw.append(port) or True)
    monkeypatch.setitem(sys.modules, 'llama.llama_config', llama)
    _run('_boot_caption_server', {'os': os, 'logging': logging})()
    assert raw == []


def test_with_no_orchestrator_the_raw_start_runs(monkeypatch):
    raw = []
    broken = types.ModuleType('integrations.service_tools.model_orchestrator')
    monkeypatch.setitem(sys.modules, 'integrations.service_tools.model_orchestrator', broken)
    llama = types.ModuleType('llama.llama_config')
    llama.LlamaConfig = lambda: types.SimpleNamespace(
        start_caption_server=lambda port: raw.append(port) or True)
    monkeypatch.setitem(sys.modules, 'llama.llama_config', llama)
    monkeypatch.delenv('HEVOLVE_VLM_CAPTION_PORT', raising=False)
    _run('_boot_caption_server', {'os': os, 'logging': logging})()
    assert raw == [8081]


def _main_boot_ns(monkeypatch, *, start_ok, caption_after_main):
    caption = []
    llama = types.ModuleType('llama.llama_config')
    llama.LlamaConfig = lambda: types.SimpleNamespace(
        config={'server_port': 8082},
        check_server_running=lambda port: False,
        start_server=lambda: start_ok)
    monkeypatch.setitem(sys.modules, 'llama.llama_config', llama)
    ns = {'os': os, 'logging': logging,
          'threading': types.SimpleNamespace(Thread=_Thread),
          '_close_chat_model_boot': lambda served: None,
          '_caption_after_main': caption_after_main,
          '_boot_caption_server': lambda: caption.append('caption')}
    return ns, caption


def test_where_the_draft_gate_said_no_the_caption_starts_once_the_main_model_is_up(
        monkeypatch):
    ns, caption = _main_boot_ns(monkeypatch, start_ok=True, caption_after_main=True)
    _run('_boot_main_server', ns)()
    assert caption == ['caption']
    assert _Thread.started == ['caption-server-boot']


def test_a_main_model_that_did_not_come_up_starts_no_caption_server_after_it(monkeypatch):
    ns, caption = _main_boot_ns(monkeypatch, start_ok=False, caption_after_main=True)
    _run('_boot_main_server', ns)()
    assert caption == []


def test_where_the_draft_gate_said_yes_the_main_boot_starts_no_second_caption(monkeypatch):
    """Then the caption already started beside the main model (as before)."""
    ns, caption = _main_boot_ns(monkeypatch, start_ok=True, caption_after_main=False)
    _run('_boot_main_server', ns)()
    assert caption == []
