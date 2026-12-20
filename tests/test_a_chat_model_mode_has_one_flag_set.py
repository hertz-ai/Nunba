"""A chat-model run mode is one flag set, written by one builder, at both spawn sites.

Owner, 12-02 ~11:00 IST: "The face's swap moves the 4B projector to the CPU at 1024 px first; the 0.8B
pauses (captions on the 4B) only if it still doesn't fit. Both revert the moment room returns."
Design: D:/claude_scratch/66e67cad/design_1201/projector_offload.md, D2, D3 and D5.

  * D2: llama_config._mode_flags turns 'gpu' / 'cpu_projector' / 'cpu_only' into llama-server flags;
    the main spawn and the caption spawn both call it.  The caption spawn's CPU branch
    (`if mmproj_path and not can_use_gpu` inside `if can_use_gpu:`) could never run.
  * D3: the mode travels as config['run_mode'] from HARTOS model_lifecycle._restart_llm and from
    LlamaLoader.load to the spawn, unchanged; use_gpu stays a read of it.  It is a property of the
    start, never written to llama_config.json, so no later launch starts in a mode chosen under
    another session's pressure.
  * D5: every flag the builder writes is spelled as the shipped binary spells it (build 12858,
    tests/fixtures/llama_server_help_b12858.txt).
  * The 'cpu_projector' image-token cap is the owner's 1024 px at the projector's own patch size
    (its GGUF header: patch 16, merge 2 -> 1024 tokens), never a typed token count.
  * The projector's share of the 4B (its file plus the CUDA compute buffer its server logged at a GPU
    start) is recorded with HARTOS's VRAM manager: that is the cpu_projector need (D1).
  * A restart must stop the server that serves: stop_server on a LlamaConfig that started nothing
    stops the llama-server on the main port, as stop_caption_server already does for its port.

No server is started: Popen is a stand-in that keeps the command and refuses.
"""
import importlib
import os
import socket
import struct
import sys
import types

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

lc = importlib.import_module('llama.llama_config')
vmod = importlib.import_module('integrations.service_tools.vram_manager')
from llama.llama_config import MODEL_PRESETS, LlamaConfig, ServerType  # noqa: E402

HELP = os.path.join(os.path.dirname(__file__), 'fixtures', 'llama_server_help_b12858.txt')
MAIN_4B = MODEL_PRESETS[0]
CAPTION_08B = next(p for p in MODEL_PRESETS if '0.8B' in p.display_name)


def _projector_file(path, patch=16, merge=2):
    """A projector GGUF header as the real one states it (clip.vision.patch_size 16,
    clip.vision.spatial_merge_size 2 in mmproj-Qwen3.5-4B-F16.gguf), plus padding for a size."""
    def s(text):
        raw = text.encode()
        return struct.pack('<Q', len(raw)) + raw
    kvs = [s('general.architecture') + struct.pack('<I', 8) + s('clip'),
           s('clip.vision.patch_size') + struct.pack('<I', 4) + struct.pack('<I', patch),
           s('clip.vision.spatial_merge_size') + struct.pack('<I', 4) + struct.pack('<I', merge)]
    path.write_bytes(b'GGUF' + struct.pack('<IQQ', 3, 0, len(kvs)) + b''.join(kvs)
                     + b'\0' * 4096)
    return str(path)


class _Installer:
    gpu_available = 'cuda'
    binary_supports_gpu = True

    def __init__(self, model, mmproj):
        self._model, self._mmproj = model, mmproj

    def find_llama_server(self, check_system_first=True, min_build=None):
        return 'C:/stand-in/llama-server.exe'

    def is_system_installation(self, path):
        return False

    def get_model_path(self, preset):
        return self._model

    def get_mmproj_path(self, preset):
        return self._mmproj

    def check_version_for_model(self, preset, binary):
        return True, 12858, 1

    def note_serving_binary(self, path):
        return None

    def is_installed(self):
        return True


class _Refused(Exception):
    pass


def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def spawn(tmp_path, monkeypatch):
    """A bare LlamaConfig whose spawns keep their command (Popen refuses)."""
    model = tmp_path / 'model.gguf'
    model.write_bytes(b'stand-in weights')
    mmproj = _projector_file(tmp_path / 'mmproj.gguf')
    cmds = []

    def _popen(cmd, *a, **k):
        cmds.append(list(cmd))
        raise _Refused('no server in a test')
    monkeypatch.setattr(lc.subprocess, 'Popen', _popen)
    monkeypatch.setattr(lc, 'publish_geometry', None)

    def make(**config):
        cfg = LlamaConfig.__new__(LlamaConfig)
        cfg.config = {'use_gpu': True, 'server_port': _free_port(), **config}
        cfg.config_dir = tmp_path
        cfg.config_file = tmp_path / 'llama_config.json'
        cfg.server_process = None
        cfg.installer = _Installer(str(model), mmproj)
        cfg.api_base = ''
        cfg._save_config = lambda: True
        cfg.check_server_running = lambda port=None: False
        cfg.check_server_type = lambda port: (ServerType.NOT_RUNNING, None)
        cfg._derive_ctx_size = lambda preset, model_path=None, experts_in_ram=False: 8192
        cfg._moe_args = lambda model_path: []
        cfg._get_vram_manager = lambda: None
        cfg._caption_server_port = lambda: 8081
        cfg._fetch_missing_caption_files = lambda preset, lock_file=None, serving=False: None
        return cfg
    return types.SimpleNamespace(make=make, cmds=cmds, mmproj=mmproj)


def _main_cmd(spawn, **config):
    cfg = spawn.make(**config)
    assert cfg._do_start_server(MAIN_4B) is False      # Popen refused
    return spawn.cmds[-1]


def _caption_cmd(spawn, **config):
    cfg = spawn.make(**config)
    assert cfg._do_start_caption_server(8081) is False
    return spawn.cmds[-1]


def _flag(cmd, name):
    return cmd[cmd.index(name) + 1] if name in cmd else None


# ── D2 at the main spawn ──────────────────────────────────────────────────────────────────────────

def test_the_main_spawn_runs_cpu_projector_with_the_projector_off_the_gpu(spawn):
    cmd = _main_cmd(spawn, run_mode='cpu_projector')
    assert _flag(cmd, '-ngl') == '99'                     # weights and KV stay on the GPU
    assert '--no-mmproj-offload' in cmd                   # the projector runs in RAM
    assert _flag(cmd, '--image-max-tokens') == '1024'     # 1024 px at patch 16 x merge 2


def test_the_main_spawn_runs_gpu_as_before(spawn):
    cmd = _main_cmd(spawn, run_mode='gpu')
    assert _flag(cmd, '-ngl') == '99' and _flag(cmd, '--flash-attn') == 'on'
    assert '--no-mmproj-offload' not in cmd and '--image-max-tokens' not in cmd
    # No mode said: as it always ran.
    assert _main_cmd(spawn, server_port=int(_flag(cmd, '--port'))) == cmd


def test_the_main_spawn_runs_cpu_only_off_the_gpu(spawn):
    """The binary's -ngl default is 'auto' (fixture), so a CPU run says 0 layers."""
    cmd = _main_cmd(spawn, run_mode='cpu_only')
    assert _flag(cmd, '-ngl') == '0'
    assert '--no-mmproj-offload' in cmd and '--flash-attn' not in cmd


def test_a_mode_word_that_is_no_ladder_mode_runs_as_the_machine_allows(spawn):
    """The orchestrator's fit words ('cpu', 'cpu_offload') ran on the GPU on a GPU machine (the
    spawn turned use_gpu back on); they still do."""
    assert _flag(_main_cmd(spawn, run_mode='cpu_offload'), '-ngl') == '99'
    assert _flag(_main_cmd(spawn, run_mode='cpu'), '-ngl') == '99'


# ── D2 at the caption spawn ───────────────────────────────────────────────────────────────────────

def test_the_caption_spawn_keeps_its_projector_off_the_gpu_on_the_cpu(spawn):
    """Red before: the branch that wrote --no-mmproj-offload sat inside `if can_use_gpu:`."""
    cmd = _caption_cmd(spawn, use_gpu=False)
    assert '--no-mmproj-offload' in cmd
    assert _flag(cmd, '-ngl') == '0'


def test_the_caption_spawn_on_the_gpu_is_unchanged(spawn):
    cmd = _caption_cmd(spawn, use_gpu=True)
    assert _flag(cmd, '-ngl') == '99' and _flag(cmd, '--flash-attn') == 'on'
    assert '--no-mmproj-offload' not in cmd


# ── D5: spelled as the shipped binary spells them ─────────────────────────────────────────────────

def test_every_flag_the_builder_writes_is_in_the_shipped_binary_s_help(spawn):
    with open(HELP, encoding='utf-8') as f:
        help_text = f.read()
    assert 'build 12858' in help_text
    cfg = spawn.make()
    written = set()
    for mode in ('gpu', 'cpu_projector', 'cpu_only'):
        written |= {a for a in cfg._mode_flags(mode, spawn.mmproj, model_path=None)
                    if a.startswith('-')}
    assert written == {'-ngl', '--flash-attn', '--no-mmproj-offload', '--image-max-tokens'}
    for flag in written:
        assert flag in help_text, flag


# ── D3: the mode reaches the spawn unchanged ──────────────────────────────────────────────────────

def test_the_loader_carries_the_mode_to_the_start(monkeypatch):
    seen = {}

    def _start(self, model_preset=None, force_new_port=False):
        seen.update(self.config)
        return True
    monkeypatch.setattr(LlamaConfig, 'start_server', _start)
    monkeypatch.setattr(LlamaConfig, '_save_config', lambda self: True)
    from models.orchestrator import LlamaLoader
    entry = types.SimpleNamespace(id='llm-qwen3.5-4b', name=MAIN_4B.display_name,
                                  files={'model': MAIN_4B.file_name})
    assert LlamaLoader().load(entry, 'cpu_projector') is True
    assert seen.get('run_mode') == 'cpu_projector'
    assert seen.get('use_gpu') is True


def test_the_restart_carries_the_mode_to_the_start_and_holds_its_room(tmp_path, monkeypatch):
    """HARTOS's _restart_llm with Nunba's own LlamaConfig: the mode reaches start_server, and the
    room the target mode needs is held from before the stop until the new server books."""
    monkeypatch.chdir(tmp_path)
    vm = vmod.VRAMManager()
    vm.get_free_vram = lambda: 5.45
    vm.detect_gpu = lambda: {'cuda_available': True, 'metal_available': False}
    vm.record_mode_measurement('llm_main', 'cpu_projector', share_gb=0.84)
    vm._allocations['llm'] = 4.67
    monkeypatch.setattr(vmod, 'vram_manager', vm)      # the one manager, as in the app
    seen = {}

    def _start(self, model_preset=None, force_new_port=False):
        seen['run_mode'] = self.config.get('run_mode')
        seen['booked'] = vm.get_allocations().get('llm')
        seen['reserve'] = vm.llm_reserve_gb()
        return True
    monkeypatch.setattr(LlamaConfig, 'start_server', _start)
    monkeypatch.setattr(LlamaConfig, 'stop_server', lambda self: None)
    monkeypatch.setattr(LlamaConfig, 'check_server_running', lambda self, port=None: False)
    monkeypatch.setattr(LlamaConfig, '_save_config', lambda self: True)
    monkeypatch.setattr(LlamaConfig, '_get_vram_manager', lambda self: vm)
    monkeypatch.setattr(LlamaConfig, '_chat_model_goes_to_gpu', lambda self: True)
    ml = importlib.import_module('integrations.service_tools.model_lifecycle')
    monkeypatch.setattr(ml, 'LIFECYCLE_STATE_FILE', tmp_path / 'lifecycle_state.json')
    assert ml.ModelLifecycleManager()._restart_llm('cpu_projector') is True
    assert seen['run_mode'] == 'cpu_projector'
    assert seen['booked'] is None                         # the old booking left before the stop
    assert seen['reserve'] == pytest.approx(vmod.VRAM_BUDGETS['llm_main'][0] - 0.84)


def test_the_start_says_its_mode_to_the_vram_manager(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    vm = vmod.VRAMManager()
    vm.get_free_vram = lambda: 5.0
    vm.detect_gpu = lambda: {'cuda_available': True, 'metal_available': False}
    vm.record_mode_measurement('llm_main', 'cpu_projector', share_gb=0.84)
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg.config = {'run_mode': 'cpu_projector'}
    cfg._get_vram_manager = lambda: vm
    cfg._chat_model_goes_to_gpu = lambda: True
    said = cfg.say_where_the_chat_model_goes()
    assert said == 'cpu_projector'
    assert vm.llm_reserve_gb() == pytest.approx(vmod.VRAM_BUDGETS['llm_main'][0] - 0.84)
    cfg._chat_model_start_ended(True, said)
    assert vm.llm_mode() == 'cpu_projector'


def test_the_run_mode_is_never_written_to_the_saved_config(tmp_path):
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg.config_dir = tmp_path
    cfg.config_file = tmp_path / 'llama_config.json'
    cfg.config = {'use_gpu': True}
    cfg.set_run_mode('cpu_projector')
    assert cfg.config == {'use_gpu': True, 'run_mode': 'cpu_projector'}
    assert cfg._save_config()
    import json
    saved = json.loads(cfg.config_file.read_text())
    assert 'run_mode' not in saved and saved['use_gpu'] is True
    assert cfg.config['run_mode'] == 'cpu_projector'      # still carried by this start
    cfg.set_run_mode('cpu_only')
    assert cfg.config['use_gpu'] is False


# ── D1's share, from this machine's own numbers ───────────────────────────────────────────────────

LOGGED = ("load_hparams: model size:         641.26 MiB\n"
          "warmup: warmup with image size = 1472 x 1472\n"
          "alloc_compute_meta:      CUDA0 compute buffer size =   223.30 MiB\n"
          "alloc_compute_meta:        CPU compute buffer size =    24.93 MiB\n")


def test_the_projector_share_is_its_file_plus_its_logged_gpu_compute_buffer(tmp_path):
    proj = _projector_file(tmp_path / 'mmproj.gguf')
    size_gb = os.path.getsize(proj) / 1024 ** 3
    assert lc.projector_share_gb(proj, LOGGED) == pytest.approx(size_gb + 223.30 / 1024)
    # No logged buffer (build 12858 does not log it at its default verbosity): the file alone.
    assert lc.projector_share_gb(proj, 'srv load_model: loaded multimodal model') == \
        pytest.approx(size_gb)
    assert lc.projector_share_gb(str(tmp_path / 'absent.gguf'), LOGGED) is None


def test_a_gpu_start_records_the_share_with_the_vram_manager(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    vm = vmod.VRAMManager()
    proj = _projector_file(tmp_path / 'mmproj.gguf')
    log = tmp_path / 'llama_server_8082.log'
    log.write_text("===== earlier start =====\n" + LOGGED.replace('223.30', '999.00')
                   + "===== this start =====\n" + LOGGED, encoding='utf-8')
    this_start = log.read_text(encoding='utf-8').index('===== this start')
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg._get_vram_manager = lambda: vm
    cfg._record_projector_share(proj, str(log), this_start)
    share = os.path.getsize(proj) / 1024 ** 3 + 223.30 / 1024
    assert vm.mode_need_gb('llm_main', 'cpu_projector') == pytest.approx(
        vmod.VRAM_BUDGETS['llm_main'][0] - share)


# ── A restart stops the server that serves ────────────────────────────────────────────────────────

def _stopper(tmp_path, status):
    """A LlamaConfig that started no server itself, with ``status`` as the server_status.json a
    spawn wrote (None: no file), and a port stop that records what it was asked to stop."""
    import json
    stopped = []
    vm = types.SimpleNamespace(_allocations={'llm': 4.67})
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg.config = {'server_port': 8082}
    cfg.config_dir = tmp_path
    cfg.server_status_file = tmp_path / 'server_status.json'
    if status is not None:
        cfg.server_status_file.write_text(json.dumps(status), encoding='utf-8')
    cfg.server_process = None
    cfg._get_vram_manager = lambda: vm
    cfg._write_server_status = lambda running, *a, **k: None
    cfg._caption_server_port = lambda: 8081
    cfg._stop_caption_listener = lambda port, pid=None: stopped.append((port, pid)) or [pid]
    return cfg, stopped, vm


NUNBA_STARTED = {'running': True, 'pid': 4242, 'port': 8082, 'started_by': 'Nunba'}


def test_stop_server_stops_the_server_nunba_started_on_the_main_port(tmp_path):
    cfg, stopped, vm = _stopper(tmp_path, NUNBA_STARTED)
    cfg.stop_server()
    assert stopped == [(8082, 4242)]                     # that PID only
    assert 'llm' not in vm._allocations
    # Never the caption server's port.
    cfg, stopped, vm = _stopper(tmp_path, dict(NUNBA_STARTED, port=8081))
    cfg.config = {'server_port': 8081}
    cfg.stop_server()
    assert stopped == []


@pytest.mark.parametrize('status', [
    None,                                                          # no record at all
    dict(NUNBA_STARTED, started_by='TrueFlow'),                    # another product's server
    dict(NUNBA_STARTED, running=False),                            # Nunba's is stopped
    dict(NUNBA_STARTED, port=8080),                                # Nunba's is on another port
])
def test_stop_server_never_stops_a_server_nunba_did_not_start(tmp_path, status):
    """rv_proj Nunba MUST FIX: start_server adopts another product's llama-server on the port on
    purpose (trueflow); a restart, a step down or an admin unload must never kill it.  The record
    of what Nunba started is the PID its spawn writes to server_status.json."""
    cfg, stopped, vm = _stopper(tmp_path, status)
    cfg.stop_server()
    assert stopped == []
    assert vm._allocations == {'llm': 4.67}               # its room stays booked
