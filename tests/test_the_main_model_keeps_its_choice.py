"""The main model stays the one chosen (#323).

Owner, 12-02, verbatim:
  * "llama config shd have the model it last started"
  * "if nunba bringsup 2b for some new vram reason then it is a regression for main model"
  * "we cannot compromise on main mod3l startup , so priority shd have given 4b it full share isnt"

Live 12-02 19:43 IST: a Qwen3-VL-2B llama-server that a test process had started on :8080 (not
Nunba's) was adopted by _do_start_server's port scan as the main model.  server_port became 8080 and
selected_model_index became 2.  auto_setup's reuse path judged "ours" the same way, by the port
alone, and its VRAM coexistence switch picked a smaller model whenever the 4B's room was short.

Design: F:/claude_scratch/66e67cad/design_1202/main_model_keeps_its_choice.md, approved by
avatar-lowvram with A1 and B1 and a recommendation on the open question:
  A   a server is kept on a main port only when server_status.json records it as Nunba's own start
      (the PID the OS socket table shows listening there) and it serves the chosen model's file.
      Nunba's own start serving another model is stopped and the chosen one started.  Anything
      else is left running, its port is not taken, and Nunba starts its own on a free port.  A
      server found running never writes the choice.
  A1  readers follow our port (the propagated LLM URL and the port registry's 'llm' entry), and
      the person is told on the chat's setup card.
  B   a saved choice gets its full share: room is made through the lifecycle's request_swap, else
      the same model starts lower on the run-mode ladder; never another model, never a download.
  B1  the 0.8B is a language model, which request_swap never evicts: it stays loaded.
  Open question: with the chosen file missing, a model found on disk answers for this run only,
      is never saved as the choice, and the person is told which model is answering.

Nothing is started, downloaded or read from the real home.  subprocess.Popen, the socket table,
/v1/models, the llama-server stop, the setup card and the start's benchmark call are doubles, and
tests/hermetic_run.py (conftest) gives the run a private home.
"""
import importlib
import json
import ntpath
import socket
import sys
import time
import types
import urllib.request
from urllib.parse import urlsplit

import pytest
import requests

import llama.llama_config as lc
from llama.llama_config import LlamaConfig, ServerType
from llama.llama_installer import MODEL_PRESETS

vmod = importlib.import_module('integrations.service_tools.vram_manager')
ml = importlib.import_module('integrations.service_tools.model_lifecycle')
consent = importlib.import_module('integrations.agent_engine.capability_setup')
platform_paths = importlib.import_module('core.platform_paths')
catalog = importlib.import_module('integrations.service_tools.model_catalog')
hartos_orchestrator = importlib.import_module('integrations.service_tools.model_orchestrator')
nunba_orchestrator = importlib.import_module('models.orchestrator')
lb = importlib.import_module('models.language_bootstrap')

CHOSEN = 0                                     # the 4B, the owner's choice
MAIN_4B = MODEL_PRESETS[CHOSEN]
LEAKED = next(i for i, p in enumerate(MODEL_PRESETS)          # the 12-02 leak: Qwen3-VL-2B
              if p.file_name.startswith('Qwen3-VL-2B'))
ON_DISK_OTHER = next(i for i, p in enumerate(MODEL_PRESETS)   # Qwen3.5-2B: on disk, not chosen
                     if p.file_name.startswith('Qwen3.5-2B'))
CAPTION_PORT = 8081
REGISTRY_PORT = 8080                           # the port registry's 'llm' default, where the leak listened
OURS_PID, FOREIGN_PID = 4242, 9999
PLENTY = 50 * 10 ** 9
#: The sizes the room check reads (model_catalog.model_weight_bytes), a double: the 4B's measured
#: weights and its projector's (HARTOS ec0f27a7e's row; these tests do not depend on that row).
SIZES = {MAIN_4B.file_name: 2_912_109_728, MAIN_4B.mmproj_file: 672_423_616}


def _sizes(real):
    """model_weight_bytes with SIZES in front of the real table (every other preset keeps its
    size)."""
    return lambda name: SIZES.get(name) or real(name)


def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _served_path(preset):
    """llama-server names its model by the path it was started with."""
    return r'C:\Users\someone\.trueflow\models' + '\\' + preset.file_name


class _Models:
    """A /v1/models answer naming ``model_id``."""
    status_code = 200

    def __init__(self, model_id):
        self._id = model_id

    def json(self):
        return {'object': 'list', 'data': [{'id': self._id, 'object': 'model'}]}


class _Installer:
    """The installer as a start reads it.  ``on_disk``: the preset indexes whose weights are here;
    ``projectors``: those whose image projector is (by default the same presets)."""
    gpu_available = 'cuda'
    binary_supports_gpu = True
    models_dir = 'C:/stand-in/models'
    os_name = 'windows'

    def __init__(self, on_disk, projectors=None):
        self.on_disk = {MODEL_PRESETS[i].file_name for i in on_disk}
        self.projectors = {MODEL_PRESETS[i].mmproj_file
                           for i in (on_disk if projectors is None else projectors)}
        self.downloads = []

    def get_model_path(self, preset):
        return _served_path(preset) if preset.file_name in self.on_disk else None

    def get_mmproj_path(self, preset):
        if preset.mmproj_file in self.projectors:
            return r'C:\Users\someone\.trueflow\models' + '\\' + preset.mmproj_file
        return None

    def find_llama_server(self, check_system_first=True, min_build=None):
        return 'C:/stand-in/llama-server.exe'

    def is_system_installation(self, path):
        return False

    def check_version_for_model(self, preset, llama_server_path=None):
        return True, 12858, 1

    def note_serving_binary(self, path):
        return None

    def is_installed(self):
        return True

    def download_model(self, preset, progress_callback=None):
        self.downloads.append(preset.display_name)
        return False


class _Box:
    """One machine: the llama-servers listening on its ports (``servers``: port -> pid and the
    preset it serves), Nunba's record of its own start (server_status.json), and what each double
    saw: the starts (``spawned``), the stops (``stopped``) and the setup-card lines (``card``)."""

    def __init__(self, tmp_path, monkeypatch, on_disk=(CHOSEN,), projectors=None):
        self.main_port = _free_port()
        self.servers = {}
        self.spawned = []
        self.stopped = []
        self.card = []
        cfg = LlamaConfig(config_dir=str(tmp_path))
        cfg.config.update(first_run=False, selected_model_index=CHOSEN,
                          server_port=self.main_port, use_gpu=True)
        assert cfg._save_config()
        cfg.installer = _Installer(on_disk, projectors)
        cfg._derive_ctx_size = lambda preset, model_path=None, experts_in_ram=False: 8192
        cfg._moe_args = lambda model_path: []
        cfg._caption_server_port = lambda: CAPTION_PORT
        cfg._get_vram_manager = lambda: None
        cfg.check_server_type = self._server_type
        cfg._stop_caption_listener = self._stop
        self.cfg = cfg
        # The catalog a kept server is synced into (the adoption's notify_loaded).
        self.catalog = []
        orchestrator = types.ModuleType('models.orchestrator')
        orchestrator.get_orchestrator = lambda: types.SimpleNamespace(
            notify_loaded=lambda *a, **k: self.catalog.append(a))
        monkeypatch.setitem(sys.modules, 'models.orchestrator', orchestrator)
        monkeypatch.setattr(lc, '_llm_measured', {'file': None, 'gb': None})
        monkeypatch.setattr(lc, 'publish_geometry', None)
        monkeypatch.setattr(lc, 'publish_setup_progress', self.card.append)
        monkeypatch.setattr(lc.subprocess, 'Popen', self._popen)
        monkeypatch.setattr(lc.requests, 'get', self._get)
        monkeypatch.setattr('core.resource_governor._listen_rows', self._listen_rows)
        monkeypatch.setattr(urllib.request, 'urlopen', self._no_benchmark)
        monkeypatch.setattr(lc.time, 'sleep', lambda s: None)
        # What the URL readers read lives in this process's environment: restored after the test.
        monkeypatch.setenv('HEVOLVE_LOCAL_LLM_URL', 'http://127.0.0.1:9/v1')
        monkeypatch.setenv('HART_LLM_PORT', str(REGISTRY_PORT))
        monkeypatch.delenv('HART_LLM_PORT')
        # The consent ask (capability_setup.ask_owner_for_setup), recorded to show that required
        # setup never makes it (owner 12-03), and the room a download is held to: the answer on
        # file from before (``consent_answer``, 'asked' until a test says otherwise), what was
        # asked (``asked``), the free disk (``free``) and where it was read (``measured``).
        self.consent_answer, self.asked = 'asked', []
        self.free, self.measured = PLENTY, []

        def ask(capability, *, reason):
            self.asked.append((capability, reason))
            return self.consent_answer

        def free_bytes(path):
            self.measured.append(str(path))
            return self.free
        monkeypatch.setattr(consent, 'ask_owner_for_setup', ask)
        monkeypatch.setattr(consent, 'setup_owner', lambda: 'owner-1')
        monkeypatch.setattr(platform_paths, 'free_bytes', free_bytes)
        monkeypatch.setattr(catalog, 'model_weight_bytes', _sizes(catalog.model_weight_bytes))

    # ── the machine ──────────────────────────────────────────────────────────────────────────────
    def foreign(self, port, preset_index, pid=FOREIGN_PID):
        """A llama-server Nunba did not start: server_status.json does not name it."""
        self.servers[port] = {'pid': pid, 'preset': MODEL_PRESETS[preset_index]}

    def ours(self, port, preset_index, pid=OURS_PID):
        """A llama-server Nunba's own spawn started and recorded (_write_server_status's shape)."""
        self.servers[port] = {'pid': pid, 'preset': MODEL_PRESETS[preset_index]}
        self.cfg.server_status_file.write_text(json.dumps({
            'running': True, 'pid': pid, 'port': port, 'started_by': 'Nunba',
            'model': MODEL_PRESETS[preset_index].display_name}), encoding='utf-8')

    def saved(self):
        return json.loads(self.cfg.config_file.read_text(encoding='utf-8'))

    def spawn(self, i=-1):
        """(port, preset) of a start."""
        cmd = self.spawned[i]
        name = ntpath.basename(cmd[cmd.index('--model') + 1])
        return (int(cmd[cmd.index('--port') + 1]),
                next(p for p in MODEL_PRESETS if p.file_name == name))

    def diag(self, **over):
        d = {'action': 'start', 'actions': ['start'], 'run_mode': 'gpu', 'gpu_type': 'cuda',
             'gpu_detected': True, 'compute_budget_mb': 8000, 'best_model_index': CHOSEN,
             'binary_mismatch': None, 'gpu_occupied': False, 'binary_current_build': 12858,
             'gpu_free_gb': 8.0, 'gpu_total_gb': 8.0, 'vram_allocations': {}}
        d.update(over)
        return d

    def auto_setup(self, monkeypatch, found=None, diag=None):
        """auto_setup with the endpoint scan answering ``found`` and the diagnosis ``diag``."""
        monkeypatch.setattr(lc, 'scan_existing_llm_endpoints', lambda: found)
        monkeypatch.setattr(lc, 'scan_openai_compatible_ports', lambda *a, **k: None)
        self.cfg.diagnose = lambda: diag or self.diag()
        return self.cfg.auto_setup()

    def record_starts(self):
        """start_server as a recorder: the preset asked for and the mode the start would read.
        What it starts serves on the main port, as Nunba's own."""
        starts = []

        def start(model_preset=None, force_new_port=False):
            starts.append({'preset': model_preset,
                           'run_mode': self.cfg.config.get('run_mode'),
                           'use_gpu': self.cfg.config.get('use_gpu')})
            self.servers[self.main_port] = {'pid': OURS_PID, 'preset': model_preset}
            return True
        self.cfg.start_server = start
        return starts

    # ── the doubles ──────────────────────────────────────────────────────────────────────────────
    def _server_type(self, port):
        if port in self.servers:
            return ServerType.EXTERNAL_LLAMA, {'status': 'ok'}
        return ServerType.NOT_RUNNING, None

    def _get(self, url, *a, **kw):
        port = urlsplit(url).port
        if url.endswith('/v1/models') and port in self.servers:
            return _Models(_served_path(self.servers[port]['preset']))
        raise requests.exceptions.ConnectionError(f'nothing answers {url} in this test')

    def _listen_rows(self, ports):
        wanted = set(ports() if callable(ports) else ports)
        return [types.SimpleNamespace(pid=s['pid'], status='LISTEN',
                                      laddr=types.SimpleNamespace(port=p))
                for p, s in self.servers.items() if p in wanted]

    def _stop(self, port, pid=None):
        s = self.servers.get(port)
        if s is None or (pid is not None and s['pid'] != pid):
            return []
        self.stopped.append((port, s['pid']))
        del self.servers[port]
        return [s['pid']]

    def _popen(self, cmd, *a, **kw):
        cmd = [str(c) for c in cmd]
        if '--port' not in cmd or '--model' not in cmd:
            raise OSError(f'no program is started in a test: {cmd[:2]}')
        self.spawned.append(cmd)
        port, preset = self.spawn()
        pid = 7000 + len(self.spawned)
        self.servers[port] = {'pid': pid, 'preset': preset}
        return types.SimpleNamespace(pid=pid, poll=lambda: None)

    @staticmethod
    def _no_benchmark(*a, **kw):
        raise OSError('no benchmark request in a test')


@pytest.fixture
def box(tmp_path, monkeypatch):
    return _Box(tmp_path, monkeypatch)


def _after_the_offer():
    """The chosen model's download is offered on its own thread, so a start never waits on it:
    wait for that thread."""
    import threading
    for t in threading.enumerate():
        if t.name == 'chosen-model-setup':
            t.join(10)
            assert not t.is_alive(), t.name


@pytest.fixture(autouse=True)
def _offers_end_inside_the_test(monkeypatch):
    """Requested after monkeypatch, so it ends first: an offer still running never reaches the
    real installer or the real disk once the doubles are undone."""
    yield
    _after_the_offer()


def _registry_llm_port():
    from core.port_registry import get_port
    return get_port('llm')


def _told(box):
    return [e.get('message', '') for e in box.card]


# ── Red test 1: a foreign 2B ─────────────────────────────────────────────────────────────────────

def test_a_foreign_2b_on_8080_is_left_alone_and_the_chosen_model_starts(box):
    """The 19:43 restart: the main port (here a free one, the live box's 8082) is empty, a 2B that
    server_status.json does not name serves on :8080.  Before: the scan adopted it, wrote
    server_port=8080 and selected_model_index=2, and started nothing."""
    box.foreign(REGISTRY_PORT, LEAKED)
    assert box.cfg.start_server() is True
    assert box.cfg.config['selected_model_index'] == CHOSEN
    assert box.saved()['selected_model_index'] == CHOSEN
    assert box.cfg.config['server_port'] == box.main_port
    assert box.saved()['server_port'] == box.main_port
    assert box.spawned, 'no model was started: the foreign 2B was adopted'
    assert box.spawn() == (box.main_port, MAIN_4B)
    assert box.stopped == [] and REGISTRY_PORT in box.servers      # not ours: never stopped
    # A1: every reader follows OUR port, not the registry default the 2B sits on.
    assert lc.os.environ['HEVOLVE_LOCAL_LLM_URL'] == f'http://127.0.0.1:{box.main_port}/v1'
    assert _registry_llm_port() == box.main_port
    # ... and the person is told, once, on the setup card.
    told = [m for m in _told(box) if str(REGISTRY_PORT) in m and str(box.main_port) in m]
    assert len(told) == 1, _told(box)


def test_auto_setup_does_not_reuse_a_foreign_2b_on_8080(box, monkeypatch):
    """auto_setup's scan finds the 2B (the canonical resolver dials the registry's 8080, and
    KNOWN_LLM_ENDPOINTS lists :8080).  Before: it reused it as the LLM and started nothing."""
    box.foreign(REGISTRY_PORT, LEAKED)
    result = box.auto_setup(monkeypatch, found={
        'name': 'llama.cpp', 'base_url': f'http://127.0.0.1:{REGISTRY_PORT}'})
    assert result['success'] is True
    assert result['diagnosis'].get('action') != 'reuse_existing'
    assert box.spawned and box.spawn() == (box.main_port, MAIN_4B)
    assert box.cfg.config['selected_model_index'] == CHOSEN
    assert box.saved()['selected_model_index'] == CHOSEN
    assert box.saved()['server_port'] == box.main_port
    assert box.stopped == [] and REGISTRY_PORT in box.servers
    assert lc.os.environ['HEVOLVE_LOCAL_LLM_URL'] == f'http://127.0.0.1:{box.main_port}/v1'
    assert _registry_llm_port() == box.main_port
    assert [m for m in _told(box) if str(REGISTRY_PORT) in m], _told(box)


def test_a_foreign_server_on_the_main_port_itself_keeps_its_port_and_ours_moves(box):
    """The foreign 2B holds the main port: its port is not taken and it is not stopped; ours
    starts on a free port, and the readers and the person follow it there (A1)."""
    box.foreign(box.main_port, LEAKED)
    assert box.cfg.start_server() is True
    assert box.cfg.config['selected_model_index'] == CHOSEN
    assert box.stopped == [] and box.servers[box.main_port]['pid'] == FOREIGN_PID
    assert box.spawned, 'no model was started: the foreign 2B was adopted'
    ours, preset = box.spawn()
    assert preset is MAIN_4B
    assert ours not in (box.main_port, REGISTRY_PORT, CAPTION_PORT)
    assert box.saved()['server_port'] == ours
    assert box.saved()['selected_model_index'] == CHOSEN
    assert lc.os.environ['HEVOLVE_LOCAL_LLM_URL'] == f'http://127.0.0.1:{ours}/v1'
    assert _registry_llm_port() == ours
    assert [m for m in _told(box) if str(box.main_port) in m and str(ours) in m], _told(box)


# ── Red test 2: our own stale start ──────────────────────────────────────────────────────────────

def test_our_own_start_serving_another_model_is_stopped_and_the_choice_started(box):
    """server_status.json names Nunba's PID on the main port, but that start serves the 2B and the
    4B is chosen (a start from before the choice changed).  Before: adopted, choice set to 2."""
    box.ours(box.main_port, LEAKED)
    assert box.cfg.start_server() is True
    assert box.stopped == [(box.main_port, OURS_PID)]
    assert box.spawn() == (box.main_port, MAIN_4B)
    assert box.saved()['selected_model_index'] == CHOSEN
    assert box.cfg.config['selected_model_index'] == CHOSEN


# ── Red test 3: our own, the right model ─────────────────────────────────────────────────────────

def test_our_own_start_serving_the_choice_is_kept_as_it_is(box):
    box.ours(box.main_port, CHOSEN)
    before = box.saved()
    assert box.cfg.start_server() is True
    assert box.spawned == [] and box.stopped == []
    assert box.saved() == before
    assert box.cfg.config['selected_model_index'] == CHOSEN


def test_auto_setup_reuses_our_own_start_serving_the_choice(box, monkeypatch):
    box.ours(box.main_port, CHOSEN)
    result = box.auto_setup(monkeypatch, found={
        'name': 'llama.cpp', 'base_url': f'http://127.0.0.1:{box.main_port}'})
    assert result['diagnosis'].get('action') == 'reuse_existing'
    assert box.spawned == [] and box.stopped == []
    assert box.saved()['selected_model_index'] == CHOSEN


# ── Red tests 4 and 5: the chosen model's full share (B, B1) ─────────────────────────────────────

def _card(monkeypatch, tmp_path, total, desktop, rows):
    """A real VRAMManager on a card of ``total`` GB: nvidia-smi's free is the total less the
    desktop and each loaded row (``rows``, name -> GB, emptied as rows are evicted)."""
    monkeypatch.chdir(tmp_path)
    vm = vmod.VRAMManager()
    loaded = dict(rows)

    def free():
        return total - desktop - sum(loaded.values())
    vm.get_free_vram = free
    vm.detect_gpu = lambda: {'cuda_available': True, 'metal_available': False,
                             'total_gb': total, 'free_gb': free(), 'name': 'stand-in'}
    vm.refresh_gpu_info = lambda force=False: vm.detect_gpu()
    return vm, loaded


def _lifecycle(monkeypatch, tmp_path, loaded, states):
    """A real ModelLifecycleManager holding ``states``; its unload is the only double: it records
    the name, marks the row unloaded (as _on_tool_stopped does) and frees its GB on the card."""
    monkeypatch.setattr(ml, 'LIFECYCLE_STATE_FILE', tmp_path / 'lifecycle_state.json')
    mgr = ml.ModelLifecycleManager()
    mgr._emit_event = lambda *a, **k: None
    evicted = []

    def unload(name):
        evicted.append(name)
        mgr._models[name].device = ml.ModelDevice.UNLOADED
        loaded.pop(name, None)
        return True
    mgr._do_unload = unload
    mgr._models.update({s.name: s for s in states})
    monkeypatch.setattr(ml, 'get_model_lifecycle_manager', lambda: mgr)
    return mgr, evicted


def _rerouting_notices(monkeypatch):
    """The 'Rerouting compute' line to the person (ModelOrchestrator._tell_rerouted), recorded."""
    mo_h = importlib.import_module('integrations.service_tools.model_orchestrator')
    told = []
    monkeypatch.setattr(mo_h.ModelOrchestrator, '_tell_rerouted', staticmethod(
        lambda entry, moved, message=None: told.append(message)))
    return told


def _state(name, model_type, priority, idle_s, in_use=0):
    return ml.ModelState(name=name, model_type=model_type, device=ml.ModelDevice.GPU,
                         priority=priority, last_access_time=time.time() - idle_s,
                         active_inference_count=in_use)


def test_the_chosen_4b_gets_its_full_share_on_an_8gb_card(box, tmp_path, monkeypatch):
    """The face, a voice and the 0.8B leave the 4B short of room.  Before: the coexistence switch
    picked a smaller model.  Now room is made through request_swap, in the lifecycle's own order,
    and the 4B starts on the GPU.  B1: the 0.8B is a language model and stays, although by its
    priority and idle time it is the most evictable row here."""
    need = MAIN_4B.size_mb / 1024
    rows = {'face': 0.3, 'tts': 1.5, 'llm-qwen3.5-0.8b': 1.2}
    short_by = 0.6                       # still short after the face, room after the voice
    desktop = 8.0 - (need - short_by) - sum(rows.values())
    vm, loaded = _card(monkeypatch, tmp_path, 8.0, desktop, rows)
    states = [_state('face', 'video_gen', ml.ModelPriority.EVICTABLE, 30),
              _state('tts', 'tts', ml.ModelPriority.IDLE, 900),
              _state('llm-qwen3.5-0.8b', 'llm', ml.ModelPriority.EVICTABLE, 3600)]
    mgr, evicted = _lifecycle(monkeypatch, tmp_path, loaded, states)
    expected = [s.name for s in ml._eviction_order(
        [s for s in states if not ml._is_language_model(s)])]
    rerouted = _rerouting_notices(monkeypatch)
    box.cfg._get_vram_manager = lambda: vm
    starts = box.record_starts()
    free_mb = int(vm.get_free_vram() * 1024)
    box.auto_setup(monkeypatch, diag=box.diag(
        actions=['downgrade_model'], action='downgrade_model', compute_budget_mb=free_mb,
        gpu_free_gb=vm.get_free_vram()))
    assert [s['preset'] for s in starts] == [MAIN_4B], 'another model was started'
    assert starts[0]['run_mode'] == 'gpu' and starts[0]['use_gpu'] is True
    assert evicted == expected == ['face', 'tts']
    assert mgr._models['llm-qwen3.5-0.8b'].device == ml.ModelDevice.GPU      # B1
    assert 'llm-qwen3.5-0.8b' in loaded
    assert box.saved()['selected_model_index'] == CHOSEN
    assert box.cfg.installer.downloads == []
    # rv_323n F3 (owner 11-29: tell the person compute is rerouted): one line, naming them.
    assert len(rerouted) == 1, rerouted
    assert all(n in rerouted[0] for n in ('face', 'tts', MAIN_4B.display_name)), rerouted


def test_a_card_that_can_never_hold_the_4b_starts_it_lower_on_the_ladder(box, tmp_path, monkeypatch):
    """A 4 GB card, a saved 4B choice, a voice in the middle of a reply (never cut).  Before: a
    smaller model.  Now the same 4B starts in the ladder's mode for the room there is."""
    need = MAIN_4B.size_mb / 1024
    vm, loaded = _card(monkeypatch, tmp_path, 4.0, 4.0 - 0.3 - (need - 0.4), {'tts': 0.3})
    mgr, evicted = _lifecycle(monkeypatch, tmp_path, loaded,
                              [_state('tts', 'tts', ml.ModelPriority.IDLE, 600, in_use=1)])
    box.cfg._get_vram_manager = lambda: vm
    starts = box.record_starts()
    free_mb = int(vm.get_free_vram() * 1024)
    box.auto_setup(monkeypatch, diag=box.diag(
        actions=['downgrade_model'], action='downgrade_model', compute_budget_mb=free_mb,
        gpu_free_gb=vm.get_free_vram(), gpu_total_gb=4.0))
    assert [s['preset'] for s in starts] == [MAIN_4B], 'another model was started'
    mode = starts[0]['run_mode']
    assert mode in vmod.MODE_LADDER['llm_main'] and mode != 'gpu', mode
    # Nothing on this card holds the 4B's weights beside the voice: the ladder's last rung.
    assert mode == 'cpu_only' and starts[0]['use_gpu'] is False
    assert evicted == [] and 'tts' in loaded                    # a row in use is never cut
    assert box.saved()['selected_model_index'] == CHOSEN
    assert box.cfg.installer.downloads == []


# ── The open question: the chosen file is missing ────────────────────────────────────────────────

def test_with_the_chosen_file_missing_a_model_on_disk_answers_for_this_run_only(tmp_path, monkeypatch):
    """Before: start_server started the first downloaded model and saved it as the choice.  The
    chosen 4B's own files are fetched behind it, without asking (owner 12-03)."""
    box = _Box(tmp_path, monkeypatch, on_disk=(ON_DISK_OTHER,))
    assert box.cfg.start_server() is True
    _after_the_offer()
    assert box.spawn() == (box.main_port, MODEL_PRESETS[ON_DISK_OTHER])
    assert box.cfg.config['selected_model_index'] == CHOSEN
    assert box.saved()['selected_model_index'] == CHOSEN
    told = [m for m in _told(box)
            if MODEL_PRESETS[ON_DISK_OTHER].display_name in m and MAIN_4B.display_name in m]
    assert len(told) == 1, _told(box)
    assert box.cfg.installer.downloads == [MAIN_4B.display_name]


def test_auto_setup_keeps_the_choice_while_a_model_on_disk_answers(tmp_path, monkeypatch):
    """Before: step 2 took the downloaded model and step 7b saved it as the choice.  The chosen
    4B's own files are fetched behind it, without asking (owner 12-03)."""
    box = _Box(tmp_path, monkeypatch, on_disk=(ON_DISK_OTHER,))
    starts = box.record_starts()
    result = box.auto_setup(monkeypatch)
    _after_the_offer()
    assert result['success'] is True
    assert [s['preset'] for s in starts] == [MODEL_PRESETS[ON_DISK_OTHER]]
    assert box.cfg.config['selected_model_index'] == CHOSEN
    assert box.saved()['selected_model_index'] == CHOSEN
    told = [m for m in _told(box)
            if MODEL_PRESETS[ON_DISK_OTHER].display_name in m and MAIN_4B.display_name in m]
    assert len(told) == 1, _told(box)
    assert box.cfg.installer.downloads == [MAIN_4B.display_name]


# ── C: the chosen model's own files come back, without asking ─────────────────────────────────────
# Owner 12-03, verbatim: "but all required setup shd be done ssilently".  While a model on disk
# stands in, the chosen model's missing files are fetched through the caption model's flow
# (_fetch_missing_files: the room check, the installer's download, the setup card) under the
# 'chat_model' card, and nobody is asked, whatever answer is on file.  The room check stays: too
# little room downloads nothing and the card says so.  A person's own click (Auto Setup's download,
# the model page's Download) passes the same room check (F1 of hartos-84's review of HARTOS
# ec0f27a7e) and downloads as before.

def _missing_box(tmp_path, monkeypatch, projector_missing):
    """The 4B is the choice and its weights (and, if ``projector_missing``, its projector) are not
    here; the 2B is on disk and stands in."""
    projectors = (ON_DISK_OTHER,) if projector_missing else (CHOSEN, ON_DISK_OTHER)
    return _Box(tmp_path, monkeypatch, on_disk=(ON_DISK_OTHER,), projectors=projectors)


def _need(box, preset=MAIN_4B):
    """The catalog size of ``preset``'s files that are missing: what the room is held to."""
    files = ([] if box.cfg.installer.get_model_path(preset) else [preset.file_name]) + (
        [] if box.cfg.installer.get_mmproj_path(preset) else [preset.mmproj_file])
    return sum(SIZES[f] for f in files)


def _downloads_land(box):
    """The installer's download at its boundary: it records the preset, reports progress as the
    real one does, and puts both files on disk.  Nothing is fetched."""
    def download(preset, progress_callback=None):
        box.cfg.installer.downloads.append(preset.display_name)
        for mb in range(0, 11):
            if progress_callback:
                progress_callback(mb * 100, 1000, f"Downloading model... {mb * 100}MB / 1000MB")
        box.cfg.installer.on_disk.add(preset.file_name)
        box.cfg.installer.projectors.add(preset.mmproj_file)
        if progress_callback:
            progress_callback(1000, 1000, 'Download complete!')
        return True
    box.cfg.installer.download_model = download


@pytest.mark.parametrize('projector_missing', [False, True], ids=['weights', 'weights_and_projector'])
@pytest.mark.parametrize('answer', ['asked', 'declined', 'unavailable'])
def test_whatever_answer_is_on_file_the_chosen_model_downloads_and_nobody_is_asked(
        tmp_path, monkeypatch, answer, projector_missing):
    """The 4B's files are gone and the 2B on disk answers for this run.  Whatever the consent store
    holds from before (a card still pending, an earlier no, no answer), nobody is asked, the 4B's
    download runs and the choice stays."""
    box = _missing_box(tmp_path, monkeypatch, projector_missing)
    box.consent_answer = answer
    assert box.cfg.start_server() is True
    _after_the_offer()
    assert box.asked == []
    assert box.cfg.installer.downloads == [MAIN_4B.display_name]
    assert box.saved()['selected_model_index'] == CHOSEN


@pytest.mark.parametrize('projector_missing', [False, True], ids=['weights', 'weights_and_projector'])
def test_the_chosen_model_downloads_with_progress_on_the_setup_card(
        tmp_path, monkeypatch, projector_missing):
    box = _missing_box(tmp_path, monkeypatch, projector_missing)
    _downloads_land(box)
    assert box.cfg.start_server() is True
    _after_the_offer()
    assert box.asked == []
    assert box.measured == [str(box.cfg.installer.models_dir)]     # room read where it lands
    assert box.cfg.installer.downloads == [MAIN_4B.display_name]
    steps = [e for e in box.card if e.get('job_type') == 'chat_model']
    assert any(e.get('status') == 'loading' for e in steps)
    last = steps[-1]
    assert last['status'] == 'done' and last['complete'] is True
    assert MAIN_4B.display_name in last['message']
    assert box.saved()['selected_model_index'] == CHOSEN


def test_too_little_room_asks_nothing_and_says_so(tmp_path, monkeypatch):
    """The caption flow's room rule: a yes could only fill the disk, so the owner is not asked
    and the card says what is needed."""
    box = _missing_box(tmp_path, monkeypatch, True)
    box.consent_answer = 'granted'
    box.free = _need(box) - 1
    assert box.cfg.start_server() is True
    _after_the_offer()
    assert box.asked == [] and box.cfg.installer.downloads == []
    last = [e for e in box.card if e.get('job_type') == 'chat_model'][-1]
    assert last['status'] == 'error' and f'{_need(box) / 1e9:.1f} GB' in last['message']


def test_auto_setup_downloads_the_chosen_model_without_asking(tmp_path, monkeypatch):
    box = _missing_box(tmp_path, monkeypatch, True)
    box.record_starts()
    assert box.auto_setup(monkeypatch)['success'] is True
    _after_the_offer()
    assert box.asked == []
    assert box.cfg.installer.downloads == [MAIN_4B.display_name]
    assert box.saved()['selected_model_index'] == CHOSEN


# F1: a person's own click is the yes; its download passes the room check only, then runs as before.

@pytest.mark.parametrize('room', [False, True], ids=['too_little_room', 'room'])
def test_first_run_auto_setup_holds_its_download_to_the_room(tmp_path, monkeypatch, room):
    box = _Box(tmp_path, monkeypatch, on_disk=())
    box.cfg.config['first_run'] = True
    box.free = _need(box) - (0 if room else 1)
    result = box.auto_setup(monkeypatch)
    assert box.asked == []                                   # no card for a click
    if room:
        assert box.cfg.installer.downloads == [MAIN_4B.display_name]
    else:
        assert box.cfg.installer.downloads == []
        assert result['success'] is False
        assert f'{_need(box) / 1e9:.1f} GB' in result['message']


@pytest.mark.parametrize('room', [False, True], ids=['too_little_room', 'room'])
def test_auto_setups_projector_download_is_held_to_the_room(tmp_path, monkeypatch, room):
    """The 4B's weights are here and its projector is not: Auto Setup's projector fetch
    (_download_mmproj_only) runs only where the projector fits."""
    box = _Box(tmp_path, monkeypatch, on_disk=(CHOSEN,), projectors=())
    box.record_starts()
    fetched = []
    box.cfg._download_mmproj_only = lambda preset: fetched.append(preset.display_name) or True
    box.free = _need(box) - (0 if room else 1)
    box.auto_setup(monkeypatch)
    assert box.asked == []
    assert fetched == ([MAIN_4B.display_name] if room else [])


@pytest.mark.parametrize('room', [False, True], ids=['too_little_room', 'room'])
def test_the_model_pages_download_is_held_to_the_room(tmp_path, monkeypatch, room):
    """The model page's Download (models/orchestrator.LlamaLoader.download)."""
    from llama.llama_installer import LlamaInstaller
    from models.orchestrator import LlamaLoader
    fetched, asked = [], []
    monkeypatch.setattr(LlamaInstaller, 'get_model_path', lambda self, preset: None)
    monkeypatch.setattr(LlamaInstaller, 'get_mmproj_path', lambda self, preset: None)
    monkeypatch.setattr(LlamaInstaller, 'download_model',
                        lambda self, preset, progress_callback=None:
                        fetched.append(preset.display_name) or False)
    monkeypatch.setattr(catalog, 'model_weight_bytes', _sizes(catalog.model_weight_bytes))
    need = sum(SIZES.values())
    monkeypatch.setattr(platform_paths, 'free_bytes', lambda path: need - (0 if room else 1))
    monkeypatch.setattr(consent, 'ask_owner_for_setup',
                        lambda capability, *, reason: asked.append(capability) or 'granted')
    entry = types.SimpleNamespace(id='llm-qwen3.5-4b', name=MAIN_4B.display_name,
                                  files={'model': MAIN_4B.file_name, 'local_dir': str(tmp_path)})
    assert LlamaLoader().download(entry) is False
    assert asked == []
    assert fetched == ([MAIN_4B.display_name] if room else [])


# ── rv_323n's forward fix of c90f8593 ─────────────────────────────────────────────────────────────

def _calls(node, names):
    """The calls under ``node`` to a function or method named in ``names``; for auto_load and
    ensure_loaded_async, only those asked for 'llm'."""
    import ast
    found = []
    for n in ast.walk(node):
        if not isinstance(n, ast.Call):
            continue
        name = getattr(n.func, 'attr', None) or getattr(n.func, 'id', None)
        if name not in names:
            continue
        if name in ('auto_load', 'ensure_loaded_async') and not (
                n.args and isinstance(n.args[0], ast.Constant) and n.args[0].value == 'llm'):
            continue
        found.append((name, n.lineno))
    return found


def test_the_cold_boot_and_the_chat_start_the_saved_choice():
    """The owner's exact case (rv_323n, the open path).  With nothing serving, app.py's cold boot
    and chatbot_routes' first chat and down-server fall-through called
    orchestrator.auto_load('llm') / ensure_loaded_async('llm'): select_best picks by free VRAM (the
    probe got the 2B at 2.5 and 2.0 GB free) and LlamaLoader.load saves that pick as the choice and
    starts it.  They now start the saved choice the way main.py's boot does,
    LlamaConfig().start_server(): one place decides the main model.  Only app.py's first-run path,
    with no choice yet, still asks the orchestrator."""
    import ast
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(lc.__file__)))

    def tree(path):
        with open(os.path.join(root, path), encoding='utf-8') as f:
            return ast.parse(f.read())
    picks = ('auto_load', 'ensure_loaded_async')
    app = tree('app.py')
    cold = next(n for n in ast.walk(app)
                if isinstance(n, ast.FunctionDef) and n.name == 'server_start_thread')
    assert _calls(cold, picks) == [], 'the cold boot still picks the main model by free memory'
    assert _calls(cold, ('start_server',))
    assert len(_calls(app, picks)) == 1                     # the first-run path, no choice yet
    chat = tree('routes/chatbot_routes.py')
    assert _calls(chat, picks) == [], 'a chat still picks the main model by free memory'
    assert len(_calls(chat, ('start_server',))) >= 2


def test_our_own_start_is_kept_when_the_socket_table_cannot_be_read(box, monkeypatch):
    """rv_323n F1 (macOS: psutil.net_connections needs root, so the listeners cannot be read).
    Our own start of the chosen model is kept on its record and its served file, as before
    c90f8593; "cannot tell" is never "another program's".  A server no record names stays
    another program's."""
    box.ours(box.main_port, CHOSEN)

    def unreadable(ports):
        raise PermissionError('AccessDenied: the socket table needs root here')
    monkeypatch.setattr('core.resource_governor._listen_rows', unreadable)
    assert box.cfg.start_server() is True
    assert box.spawned == [] and box.stopped == []
    assert not [m for m in _told(box) if 'Another program' in m]


def test_a_foreign_server_stays_foreign_when_the_socket_table_cannot_be_read(box, monkeypatch):
    box.foreign(REGISTRY_PORT, LEAKED)
    monkeypatch.setattr('core.resource_governor._listen_rows',
                        lambda ports: (_ for _ in ()).throw(PermissionError('needs root')))
    assert box.cfg.start_server() is True
    assert box.spawn() == (box.main_port, MAIN_4B)
    assert box.saved()['selected_model_index'] == CHOSEN


def test_diagnose_names_the_saved_choice_not_a_smaller_model(box, tmp_path, monkeypatch):
    """rv_323n F4: diagnose took its 'best' from select_best('llm') and said 'downgrade_model',
    "Selecting a smaller model" (shown by Demopage.js), while auto_setup now starts the chosen 4B.
    A saved choice is what diagnose names."""
    need = MAIN_4B.size_mb / 1024
    vm, _ = _card(monkeypatch, tmp_path, 8.0, 8.0 - (need - 0.6), {})
    box.cfg._get_vram_manager = lambda: vm
    monkeypatch.setattr(vmod, 'vram_manager', vm)
    import models.orchestrator as mo
    smaller = types.SimpleNamespace(name=MODEL_PRESETS[ON_DISK_OTHER].display_name,
                                    files={'model': MODEL_PRESETS[ON_DISK_OTHER].file_name})
    monkeypatch.setattr(mo, 'get_orchestrator',
                        lambda: types.SimpleNamespace(select_best=lambda model_type: smaller))
    diag = box.cfg.diagnose()
    assert diag['best_model_index'] == CHOSEN
    assert 'downgrade_model' not in diag['actions']
    assert 'smaller model' not in diag['message']


def test_a_start_that_fails_after_room_was_made_gives_the_room_back(box, tmp_path, monkeypatch):
    """rv_323n F3: the rows evicted for the 4B come back when its start fails (the lifecycle's
    undo_swap, as ModelOrchestrator.load does on every exit that did not take the GPU), and
    nobody is told of a rerouting that did not happen."""
    need = MAIN_4B.size_mb / 1024
    rows = {'face': 1.0}
    vm, loaded = _card(monkeypatch, tmp_path, 8.0, 8.0 - (need - 0.5) - 1.0, rows)
    mgr, evicted = _lifecycle(monkeypatch, tmp_path, loaded,
                              [_state('face', 'video_gen', ml.ModelPriority.EVICTABLE, 30)])
    undone = []
    mgr.undo_swap = lambda evicted_for: undone.append(evicted_for) or []
    rerouted = _rerouting_notices(monkeypatch)
    box.cfg._get_vram_manager = lambda: vm
    box.cfg.start_server = lambda model_preset=None, force_new_port=False: False
    result = box.auto_setup(monkeypatch)
    assert result['success'] is False
    assert evicted == ['face']
    assert undone == ['llm']
    assert rerouted == []


# ── rv_7b8d's forward fix of 7b8d84ba: the page's bootstrap and the cold boot's spawn ─────────────

def _the_apps_llm_rows(tmp_path, monkeypatch, on_disk):
    """The app's one orchestrator, over a private catalog holding the LLM rows the app's catalog
    holds: HARTOS's seed and Nunba's presets, so two rows name the 4B's file, as they do live.
    Nunba's LLM loader is its loader.  ``on_disk``: the presets whose weights are here."""
    from models.catalog import populate_llm_presets
    rows = catalog.ModelCatalog(catalog_path=str(tmp_path / 'model_catalog.json'))
    rows._populate_llm_models()
    populate_llm_presets(rows)
    orch = hartos_orchestrator.ModelOrchestrator(catalog=rows)
    orch.register_loader('llm', nunba_orchestrator.LlamaLoader())
    here = {MODEL_PRESETS[i].file_name for i in on_disk}
    for row in rows.list_by_type('llm'):
        row.downloaded = row.files.get('model') in here
    monkeypatch.setattr(hartos_orchestrator, '_orchestrator_instance', orch)
    monkeypatch.setattr(nunba_orchestrator, '_loaders_registered', True)
    return orch


def test_the_page_bootstrap_starts_the_saved_4b_at_low_free_vram(tmp_path, monkeypatch):
    """rv_7b8d F-A, seen live (gui_app.log.2, 12-02 11:04:23).  A returning person opens the page
    (POST /api/ai/bootstrap: Agent.js on every mount), the 4B is the saved choice and 1.87 GB of
    the card is free.  The bootstrap's main-model step asked orchestrator.auto_load, which picked
    llm-qwen3.5-2b-vl by free VRAM, and LlamaLoader.load saved that as the choice and started it.
    The step starts the saved choice through LlamaConfig.start_server, as app.py's cold boot and
    the chat do, the setup card names that model, and the choice is not written."""
    home = tmp_path / 'home'
    person = LlamaConfig(config_dir=str(home / '.nunba'))
    person.config.update(first_run=False, selected_model_index=CHOSEN)
    assert person._save_config()
    monkeypatch.setattr(lc, 'home_dir', lambda: home)        # LlamaConfig() reads the person's config
    vm, _ = _card(monkeypatch, tmp_path, 8.0, 8.0 - 1.87, {})
    monkeypatch.setattr(vmod, 'vram_manager', vm)
    _lifecycle(monkeypatch, tmp_path, {}, [])
    orch = _the_apps_llm_rows(tmp_path, monkeypatch, on_disk=(CHOSEN, ON_DISK_OTHER))
    picked = []
    by_free_vram = orch.auto_load
    orch.auto_load = lambda *a, **k: picked.append(a) or by_free_vram(*a, **k)
    started = []

    def start(self, model_preset=None, force_new_port=False):
        """The model a start serves: the one asked for, else the saved choice."""
        started.append(model_preset or MODEL_PRESETS[self.config['selected_model_index']])
        return True
    monkeypatch.setattr(LlamaConfig, 'start_server', start)
    monkeypatch.setattr(lb, '_state', lb.BootstrapState())
    monkeypatch.setattr(lb, 'BOOTSTRAP_ORDER', [lb.ModelType.LLM])     # the main-model step
    lb._bootstrap_worker('en')
    saved = json.loads(person.config_file.read_text(encoding='utf-8'))
    assert saved['selected_model_index'] == CHOSEN, (
        f"the bootstrap saved {MODEL_PRESETS[saved['selected_model_index']].display_name}")
    assert picked == [], 'the main model was picked by free VRAM'
    assert [p.display_name for p in started] == [MAIN_4B.display_name]
    step = lb.get_status()['steps'][lb.ModelType.LLM]
    assert step['model_name'] == MAIN_4B.display_name, step
    assert step['status'] == 'ready', step


def test_a_cold_boot_spawn_marks_the_chosen_model_loaded(tmp_path, monkeypatch):
    """rv_7b8d F-B.  Since 7b8d84ba app.py's cold boot starts the choice through start_server, in
    place of orchestrator.auto_load, whose load marked the row loaded.  start_server's spawn told
    nobody (only a server found running was synced, notify_loaded), so after a cold boot no llm row
    was loaded: the bootstrap's guard (_serving_entry) never saw the 4B serving, and every page
    open went on to F-A.  A spawn marks its row loaded, on the device it runs on."""
    box = _Box(tmp_path, monkeypatch)
    monkeypatch.setitem(sys.modules, 'models.orchestrator', nunba_orchestrator)   # not the box's recorder
    vm, _ = _card(monkeypatch, tmp_path, 8.0, 1.0, {})
    monkeypatch.setattr(vmod, 'vram_manager', vm)
    _lifecycle(monkeypatch, tmp_path, {}, [])
    orch = _the_apps_llm_rows(tmp_path, monkeypatch, on_disk=(CHOSEN,))
    assert lb._serving_entry(orch, lb.ModelType.LLM, None) is None      # a cold boot: nothing serves
    assert box.cfg.start_server() is True
    assert box.spawn() == (box.main_port, MAIN_4B)                       # a new server, none kept
    serving = lb._serving_entry(orch, lb.ModelType.LLM, None)
    assert serving is not None, 'the spawned 4B is not loaded in the catalog'
    assert serving.files['model'] == MAIN_4B.file_name
    assert serving.device == 'gpu'
    assert box.saved()['selected_model_index'] == CHOSEN


# ── #349: auto-setup waits for a start that is under way ─────────────────────────────────────────

def _main_port_checks(box, monkeypatch):
    """Each main-port check (check_server_type on the main port, and what it said) and each wait
    step (lc.time.sleep), in the order they happened."""
    seen = []
    check = box._server_type

    def server_type(port):
        answer = check(port)
        if port == box.main_port:
            seen.append(('check', answer[0]))
        return answer
    box.cfg.check_server_type = server_type
    monkeypatch.setattr(lc.time, 'sleep', lambda s: seen.append(('wait', s)))
    return seen


def _a_start_under_way(box, monkeypatch):
    """Another starter holds the start lock (.server_starting.lock, fresh) and nothing listens on
    the main port yet.  Its start ends during the first wait step: the chosen 4B serves on the main
    port as Nunba's own and the lock goes."""
    lock = box.cfg.config_dir / '.server_starting.lock'
    lock.write_text('4242')
    seen = _main_port_checks(box, monkeypatch)

    def sleep(s):
        seen.append(('wait', s))
        if lock.exists():
            box.ours(box.main_port, CHOSEN)
            lock.unlink()
    monkeypatch.setattr(lc.time, 'sleep', sleep)
    return seen


def test_setup_waits_for_a_start_under_way_and_the_4b_keeps_its_gpu_place(box, tmp_path, monkeypatch):
    """Live 12-06 (#349; hartos-c9's read of the logs, rv_349design).  The boot spawned the 4B at
    11:44:18,696 IST and held .server_starting.lock.  An auto-setup run checked the main port 1-2 s
    later, before anything listened there, so the check said "not running".  Its step 0 did not
    wait on the start lock that every other starter waits on, so the 4B's room was counted from
    the free memory alone (1.28 GB for a 4.64 GiB booking): it was booked to 'cpu_only' and
    use_gpu was saved off, while the start under way put it on the GPU (-ngl 99).  Step 0 waits on
    that lock first; the start ends, the port answers as ours serving the choice, and the 4B keeps
    its place."""
    vm, loaded = _card(monkeypatch, tmp_path, 8.0, 8.0 - 1.28, {})
    vm._allocations['llm'] = 4.64                      # the start under way booked its 4.64 GiB
    box.cfg._get_vram_manager = lambda: vm
    mgr, evicted = _lifecycle(monkeypatch, tmp_path, loaded, [])
    seen = _a_start_under_way(box, monkeypatch)
    starts = box.record_starts()
    box.auto_setup(monkeypatch, diag=box.diag(compute_budget_mb=7403, gpu_free_gb=1.28))
    first = next(i for i, (what, _) in enumerate(seen) if what == 'check')
    assert any(what == 'wait' for what, _ in seen[:first]), (
        'the main port was checked while the start under way still held the lock')
    assert seen[first] == ('check', ServerType.EXTERNAL_LLAMA)
    assert [s['preset'] for s in starts] == [MAIN_4B]
    assert starts[0]['run_mode'] in (None, 'gpu'), (
        f"the 4B the start put on the GPU was booked to {starts[0]['run_mode']!r}")
    assert starts[0]['use_gpu'] is True
    assert evicted == [], 'room was made for a model that already holds its room'
    assert box.saved()['use_gpu'] is True
    assert box.saved()['selected_model_index'] == CHOSEN


def test_with_no_start_under_way_setup_checks_the_main_port_at_once(box, tmp_path, monkeypatch):
    """The other side of #349: no start lock and nothing listening.  Step 0 checks the port at
    once, with no wait, and goes on as before: the port is not running and the chosen 4B is
    started on the GPU."""
    vm, loaded = _card(monkeypatch, tmp_path, 8.0, 0.5, {})
    box.cfg._get_vram_manager = lambda: vm
    _lifecycle(monkeypatch, tmp_path, loaded, [])
    seen = _main_port_checks(box, monkeypatch)
    starts = box.record_starts()
    box.auto_setup(monkeypatch)
    assert seen and seen[0] == ('check', ServerType.NOT_RUNNING), seen[:3]
    assert [s['preset'] for s in starts] == [MAIN_4B]
    assert starts[0]['run_mode'] in (None, 'gpu'), starts[0]


def test_a_4b_that_comes_up_after_setups_first_look_keeps_its_gpu_place(box, tmp_path, monkeypatch):
    """#349, the other order of the same two starters (hartos-c9's read: "take the read again at
    the decision point").  Live 12-06: step 0 read the main port at 11:44:20 IST, the scan ran
    until 11:44:49, and the 4B the boot started was serving by 11:45:03, yet the room was sized
    from step 0's read, 43 s old: "not running", so the 4B's own 4.64 GiB did not count as its
    room and it was booked to 'cpu_only' while it ran on the GPU.  Here no start lock is held when
    step 0 looks; the boot's start finishes right after that look.  The decision reads the main
    port again, finds the 4B ours and serving the choice, and it keeps its place."""
    vm, loaded = _card(monkeypatch, tmp_path, 8.0, 8.0 - 1.28, {})
    vm._allocations['llm'] = 4.64                      # the boot's start booked its 4.64 GiB
    box.cfg._get_vram_manager = lambda: vm
    mgr, evicted = _lifecycle(monkeypatch, tmp_path, loaded, [])
    seen = _main_port_checks(box, monkeypatch)
    check = box.cfg.check_server_type

    def server_type(port):
        answer = check(port)
        if port == box.main_port and port not in box.servers:
            box.ours(box.main_port, CHOSEN)            # the boot's start ends just after this look
        return answer
    box.cfg.check_server_type = server_type
    starts = box.record_starts()
    box.auto_setup(monkeypatch, diag=box.diag(compute_budget_mb=7403, gpu_free_gb=1.28))
    assert seen[0] == ('check', ServerType.NOT_RUNNING), seen[:3]
    assert [s['preset'] for s in starts] == [MAIN_4B]
    assert starts[0]['run_mode'] in (None, 'gpu'), (
        f"the 4B serving on the GPU was booked to {starts[0]['run_mode']!r} from a read "
        f"taken before it came up")
    assert starts[0]['use_gpu'] is True
    assert evicted == [], 'room was made for a model that already holds its room'
    assert box.saved()['use_gpu'] is True


def test_a_main_port_that_refuses_the_connection_is_still_not_running(box, monkeypatch):
    """Nothing listening (a refused connection) stays NOT_RUNNING: the start-lock wait in step 0
    never makes a dead port count as serving."""
    del box.cfg.check_server_type

    def refused(url, *a, **kw):
        raise requests.exceptions.ConnectionError(f'refused: {url}')
    monkeypatch.setattr(lc.requests, 'get', refused)
    assert box.cfg.check_server_type(box.main_port) == (ServerType.NOT_RUNNING, None)
