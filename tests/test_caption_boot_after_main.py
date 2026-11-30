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


def _gate_block():
    """main.py's own draft-gate block, run as written: the contiguous statements of
    _deferred_platform_init from the HEVOLVE_DRAFT_FIRST read through the `if _boot_draft:` that
    starts the caption server beside the main model (lifted as
    test_chat_model_room_is_said_before_its_start.py lifts its boot block).  Review rv_capro of
    2aea15e0: the tests above take _caption_after_main as a given value, so a change to the real
    line (its mutants M1, M2) passed them all.  A whole slice, so a statement added inside it runs
    too; the names check fails loudly when the block's shape changes."""
    tree = ast.parse(open(MAIN, encoding='utf-8').read())
    outer = next(n for n in tree.body
                 if isinstance(n, ast.FunctionDef) and n.name == '_deferred_platform_init')
    body = outer.body

    def assigns(node, name):
        return any(isinstance(t, ast.Name) and t.id == name
                   for s in ast.walk(node) if isinstance(s, ast.Assign) for t in s.targets)

    first = next(i for i, n in enumerate(body)
                 if isinstance(n, ast.Assign) and assigns(n, '_draft_env'))
    last = next(i for i, n in enumerate(body)
                if isinstance(n, ast.Assign) and assigns(n, '_caption_after_main')) + 1
    block = body[first:last + 1]
    assert isinstance(block[-1], ast.If) and ast.unparse(block[-1].test) == '_boot_draft'
    assigned = [t.id for n in block if isinstance(n, ast.Assign)
                for t in n.targets if isinstance(t, ast.Name)]
    assert assigned == ['_draft_env', '_main_env', '_boot_main', '_caption_after_main'], assigned
    assert [n.name for n in block if isinstance(n, ast.FunctionDef)] == ['_boot_caption_server']
    return ast.Module(body=block, type_ignores=[])


def _gate(monkeypatch, env, decided):
    """Run the gate block with HEVOLVE_DRAFT_FIRST = env (None: unset), where
    LlamaConfig.should_boot_draft answers ``decided`` (an exception: raises it).  Threads are
    recorded by name and never run, so nothing starts."""
    if env is None:
        monkeypatch.delenv('HEVOLVE_DRAFT_FIRST', raising=False)
    else:
        monkeypatch.setenv('HEVOLVE_DRAFT_FIRST', env)
    monkeypatch.delenv('HEVOLVE_EAGER_LLM', raising=False)
    monkeypatch.delenv('NUNBA_DISABLE_LLAMA_AUTOSTART', raising=False)
    asked, started = [], []

    def should_boot_draft(*, refresh=False):
        asked.append(refresh)
        if isinstance(decided, Exception):
            raise decided
        return decided

    class _Recorder:
        def __init__(self, target=None, daemon=None, name=None):
            self.name = name

        def start(self):
            started.append(self.name)

    llama = types.ModuleType('llama.llama_config')
    llama.LlamaConfig = types.SimpleNamespace(should_boot_draft=should_boot_draft)
    monkeypatch.setitem(sys.modules, 'llama.llama_config', llama)
    ns = {'os': os, 'logging': logging, 'threading': types.SimpleNamespace(Thread=_Recorder),
          '_close_chat_model_boot': lambda served: None}
    exec(compile(_gate_block(), MAIN, 'exec'), ns)
    return ns['_boot_draft'], ns['_caption_after_main'], started, asked


BESIDE = ['caption-server-boot']


@pytest.mark.parametrize('env, decided, boot_draft, caption_after_main, started, asked', [
    (None, True, True, False, BESIDE, [True]),  # gate yes: started beside the main model
    (None, False, False, True, [], [True]),     # gate no: started once the main model is up
    ('0', None, False, False, [], []),          # HEVOLVE_DRAFT_FIRST=0: not started at boot
    ('1', None, True, False, BESIDE, []),       # HEVOLVE_DRAFT_FIRST=1: beside the main model
])
def test_the_real_gate_block_decides_when_the_caption_server_starts(
        monkeypatch, env, decided, boot_draft, caption_after_main, started, asked):
    assert _gate(monkeypatch, env, decided) == (boot_draft, caption_after_main, started, asked)


def test_a_gate_that_cannot_decide_starts_the_caption_beside_the_main_model(monkeypatch):
    """should_boot_draft failing takes the safe default (_boot_draft True): no second start."""
    assert _gate(monkeypatch, None, RuntimeError('no CUDA probe')) == (True, False, BESIDE, [True])
