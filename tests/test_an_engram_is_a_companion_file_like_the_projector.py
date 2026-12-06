"""Qwen4-35B-A3B and its engram n-gram table, as model management carries a projector.

Owner, 2026-12-04: "we need to start supporting qwen4 35B A3B via quant within
5GB VRAM" and "hope we will setup with engram added to framework similar to
mtp and vison projector in model management".  His answers: UD-Q3_K_XL as a
fixed preset, MTP OFF when the experts are in RAM.  Design:
F:/claude_scratch/3a9b530c/design_1204/qwen4_engram_design.md.

unsloth publishes the quant as two shards in a repo folder: the weights
(19,360,743,520 bytes) and the engram table (11,520,258,240 bytes), plus the
projector at the repo root.  The engram follows the projector's route:

  * the preset declares it (engram_file, the local name; engram_source_file,
    the repo path), and the weights' repo path (source_file);
  * download_model fetches it beside the weights, never when a whole one is
    in any models folder; is_model_downloaded and the room check count it;
    get_engram_path finds it, complete by HARTOS's one rule;
  * the main spawn passes it next to --mmproj (HARTOS engram_args), tells
    mtp_spec_args where the experts are, and sizes the context from what the
    GPU holds (HARTOS gpu_resident_bytes);
  * the preset's runtime family (qwen4) gets the qwen3.5 context tiers and its
    own card's sampling.

HTTP, the --help probe, the GGUF reader and the GPU reading are the injected
boundaries.  No server starts: Popen keeps the command and refuses.
"""
import importlib
import io
import ntpath
import os
import socket
import sys
import types
import urllib.request
from types import SimpleNamespace

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import integrations.service_tools.model_catalog as mc  # noqa: E402

# The module, not the package's vram_manager attribute (the singleton
# integrations.service_tools re-exports under the module's own name).
vmod = importlib.import_module('integrations.service_tools.vram_manager')
from core.llama_geometry import CTX_TIERS, derive_ctx_size  # noqa: E402

import llama.llama_config as lc  # noqa: E402
import llama.llama_installer as li  # noqa: E402
from llama.llama_config import LlamaConfig, ServerType  # noqa: E402
from llama.llama_installer import MODEL_PRESETS, LlamaInstaller, ModelPreset  # noqa: E402

GIB = 1024 ** 3
NAME = 'Qwen4-35B-A3B MoE UD-Q3_K_XL'
REPO = 'unsloth/Qwen4-35B-A3B-GGUF'
SHARD1 = 'Qwen4-35B-A3B-UD-Q3_K_XL-00001-of-00002.gguf'
ENGRAM = 'engram-Qwen4-35B-A3B-IQ4_NL.gguf'
MMPROJ = 'mmproj-Qwen4-35B-A3B-F16.gguf'
# The non-expert share of shard 1 is not measured yet; 2.0 GiB stands in.
NON_EXPERT = 2 * GIB
HELP = ('--spec-type none,draft-simple,draft-mtp,ngram-simple\n'
        '--shard, --ple FNAME,...   extra GGUF shards to load\n')


def _qwen4():
    return next(p for p in MODEL_PRESETS if p.display_name == NAME)


def qwen4_facts():
    return {'architecture': 'qwen4moe', 'weight_bytes': 19_360_743_520,
            'moe': True, 'experts_total': 256, 'experts_used': 8,
            'expert_bytes': 19_360_743_520 - NON_EXPERT,
            'non_expert_bytes': NON_EXPERT, 'block_count': 40,
            'mtp': True, 'mtp_layers': 1}


# ── the preset ───────────────────────────────────────────────────────────────

def test_the_qwen4_preset_is_appended_and_declares_its_files():
    """APPENDED: selected_model_index is a position into MODEL_PRESETS."""
    p = MODEL_PRESETS[-1]
    assert p.display_name == NAME
    assert (p.repo_id, p.file_name, p.source_file) == (
        REPO, SHARD1, 'UD-Q3_K_XL/' + SHARD1)
    assert (p.engram_file, p.engram_source_file) == (
        ENGRAM, 'UD-Q3_K_XL/Qwen4-35B-A3B-UD-Q3_K_XL-00002-of-00002.gguf')
    assert p.has_vision and (p.mmproj_file, p.mmproj_source_file) == (
        MMPROJ, 'mmproj-F16.gguf')
    assert p.min_build == li.MIN_LLAMACPP_BUILD_QWEN4 == 12969
    assert p.runtime_family == li.QWEN4_RUNTIME_FAMILY == 'qwen4'


def test_a_preset_round_trips_its_new_fields_with_their_defaults():
    plain = ModelPreset('X', 'o/r', 'x.gguf')
    assert plain.source_file == 'x.gguf'
    assert plain.engram_file is None and plain.engram_source_file is None
    with_engram = ModelPreset('Y', 'o/r', 'y.gguf', engram_file='e-y.gguf',
                              source_file='Q/y.gguf')
    assert (with_engram.source_file, with_engram.engram_file,
            with_engram.engram_source_file) == ('Q/y.gguf', 'e-y.gguf', 'e-y.gguf')
    # Every earlier preset keeps its weights at the repo root and has no engram.
    for p in MODEL_PRESETS[:-1]:
        assert p.source_file == p.file_name and p.engram_file is None, p.display_name


def test_the_qwen4_family_is_one_declared_family():
    assert lc._runtime_family(_qwen4()) == 'qwen4'
    assert lc._runtime_family(MODEL_PRESETS[0]) == li.QWEN35_RUNTIME_FAMILY
    assert lc._runtime_family(SimpleNamespace(runtime_family=None)) is None


# ── download / find / complete ───────────────────────────────────────────────

class _Http:
    """urllib.request.urlopen as the installer reads it; records each URL."""

    def __init__(self):
        self.urls = []

    def __call__(self, req, timeout=None):
        self.urls.append(req.full_url)
        body = b'GGUF' + bytes(60)

        class _Resp:
            headers = {'Content-Length': str(len(body))}
            _b = io.BytesIO(body)

            def read(self, n=-1):
                return self._b.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return _Resp()


@pytest.fixture
def disk(tmp_path, monkeypatch):
    models = tmp_path / 'models'
    sibling = tmp_path / 'sibling'
    sibling.mkdir()
    monkeypatch.setattr(li, 'SIBLING_MODEL_DIRS', [sibling])
    monkeypatch.setattr(li, '_HF_CACHE_DIR', tmp_path / 'no-hf-cache')
    http = _Http()
    monkeypatch.setattr(urllib.request, 'urlopen', http)
    inst = LlamaInstaller(models_dir=str(models))
    inst.default_models_dir = models
    return SimpleNamespace(models=models, sibling=sibling, http=http, inst=inst)


def _resolve(path):
    return f'https://huggingface.co/{REPO}/resolve/main/{path}'


def test_download_fetches_the_weights_from_their_folder_and_the_engram_like_the_projector(disk):
    assert disk.inst.download_model(_qwen4()) is True
    assert disk.http.urls == [
        _resolve('UD-Q3_K_XL/' + SHARD1),
        _resolve('mmproj-F16.gguf'),
        _resolve('UD-Q3_K_XL/Qwen4-35B-A3B-UD-Q3_K_XL-00002-of-00002.gguf'),
    ]
    for local in (SHARD1, MMPROJ, ENGRAM):
        assert (disk.models / local).is_file(), local


def _whole_engram_at(folder, monkeypatch):
    """A whole engram: the GGUF magic at a scaled-down registered size."""
    monkeypatch.setitem(mc.MODEL_WEIGHT_BYTES, ENGRAM, (64, 'test: scaled down'))
    monkeypatch.setattr(mc, 'GGUF_MIN_BYTES', 16)
    path = folder / ENGRAM
    path.write_bytes(b'GGUF' + bytes(60))
    return path


def test_an_engram_in_a_sibling_models_folder_is_found_and_not_downloaded_again(
        disk, monkeypatch):
    path = _whole_engram_at(disk.sibling, monkeypatch)
    assert disk.inst.get_engram_path(_qwen4()) == str(path)
    assert disk.inst.download_model(_qwen4()) is True
    assert not any('00002-of-00002' in u for u in disk.http.urls), disk.http.urls
    assert not (disk.models / ENGRAM).exists()


def test_a_partial_engram_is_not_found(disk, monkeypatch):
    """Short of its registered size (a cut download) it is not the engram."""
    monkeypatch.setitem(mc.MODEL_WEIGHT_BYTES, ENGRAM, (64, 'test: scaled down'))
    monkeypatch.setattr(mc, 'GGUF_MIN_BYTES', 16)
    (disk.sibling / ENGRAM).write_bytes(b'GGUF' + bytes(20))
    assert disk.inst.get_engram_path(_qwen4()) is None


def test_the_model_is_downloaded_only_with_its_engram(disk, monkeypatch):
    disk.models.mkdir()
    with open(disk.models / SHARD1, 'wb') as f:      # past the 100 MB floor
        f.write(b'GGUF')
        f.truncate(100_000_001)
    (disk.models / MMPROJ).write_bytes(b'GGUF' + bytes(2000))
    assert disk.inst.is_model_downloaded(_qwen4()) is False
    _whole_engram_at(disk.models, monkeypatch)
    assert disk.inst.is_model_downloaded(_qwen4()) is True


# ── the room check and the start's choice ────────────────────────────────────

class _Installer:
    """The installer as the spawn and the room check read it."""
    gpu_available = 'cuda'
    binary_supports_gpu = True

    def __init__(self, exe='', model=None, mmproj=None, engram=None, on_disk=()):
        self.exe, self.model, self.mmproj, self.engram = exe, model, mmproj, engram
        self.on_disk = set(on_disk)
        self.models_dir = 'C:/stand-in/models'

    def find_llama_server(self, check_system_first=True, min_build=None):
        return self.exe

    def is_system_installation(self, path):
        return False

    def get_model_path(self, preset):
        if self.on_disk:
            return ('C:/m/' + preset.file_name) if preset.file_name in self.on_disk else None
        return self.model

    def get_mmproj_path(self, preset):
        return self.mmproj

    def get_engram_path(self, preset):
        return self.engram

    def check_version_for_model(self, preset, binary):
        return True, 12973, 12969

    def note_serving_binary(self, path):
        return None

    def is_installed(self):
        return True

    def download_model(self, preset, progress_callback=None):
        return False


def test_the_room_check_counts_a_missing_engram(monkeypatch):
    import core.platform_paths as platform_paths
    inst = _Installer(model='C:/m/' + SHARD1, mmproj='C:/m/' + MMPROJ, engram=None)
    monkeypatch.setattr(platform_paths, 'free_bytes', lambda path: 200 * GIB)
    missing, need, verdict, _why = lc.model_files_room(inst, _qwen4())
    assert (missing, need, verdict) == ([ENGRAM], 11_520_258_240, 'fits')
    monkeypatch.setattr(platform_paths, 'free_bytes', lambda path: 5 * GIB)
    assert lc.model_files_room(inst, _qwen4())[2] == 'no_room'


def _bare_config(installer):
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg.config = {'use_gpu': True}
    cfg.installer = installer
    return cfg


def test_weights_without_their_engram_are_not_served_and_a_model_on_disk_stands_in():
    """Without its second shard the model does not load; the start serves a
    model that is whole, and the chosen one's missing file is fetched."""
    inst = _Installer(on_disk={SHARD1, MODEL_PRESETS[0].file_name}, engram=None)
    preset, path, stand_in = _bare_config(inst)._model_to_serve(_qwen4())
    assert (preset, stand_in) == (MODEL_PRESETS[0], True)
    assert path == 'C:/m/' + MODEL_PRESETS[0].file_name
    inst.engram = 'C:/m/' + ENGRAM
    assert _bare_config(inst)._model_to_serve(_qwen4()) == (
        _qwen4(), 'C:/m/' + SHARD1, False)


def test_the_files_present_check_and_the_card_name_the_missing_engram(monkeypatch):
    import core.platform_paths as platform_paths
    inst = _Installer(model='C:/m/' + SHARD1, mmproj='C:/m/' + MMPROJ, engram=None)
    cfg = _bare_config(inst)
    assert cfg._caption_files_present(_qwen4()) is False
    cards = []
    monkeypatch.setattr(lc, 'publish_setup_progress', cards.append)
    monkeypatch.setattr(platform_paths, 'free_bytes', lambda path: 200 * GIB)
    assert cfg._fetch_chosen_model(_qwen4()) is False      # the stub download fails
    assert 'n-gram table' in cards[0]['message'], cards[0]


# ── the main spawn ───────────────────────────────────────────────────────────

class _Card:
    """The VRAM manager as the spawn reads it: a CUDA card with ``free_gb``."""

    def __init__(self, free_gb):
        self.free_gb = free_gb
        self._allocations = {}

    def refresh_gpu_info(self, force=False):
        return {'free_gb': self.free_gb, 'total_gb': 8.0, 'cuda_available': True}

    def detect_gpu(self):
        return self.refresh_gpu_info()

    def get_free_vram(self):
        return self.free_gb

    def get_allocations(self):
        return dict(self._allocations)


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
    """The main spawn on an 8 GB card, with the real placement, MTP, engram and
    context answers; the GGUF reader, the --help probe and Popen are doubles."""
    exe = tmp_path / 'llama-server.exe'
    exe.write_bytes(b'x')
    model = tmp_path / SHARD1
    model.write_bytes(b'GGUF')
    mmproj = tmp_path / MMPROJ
    mmproj.write_bytes(b'GGUF')
    engram = tmp_path / ENGRAM
    engram.write_bytes(b'GGUF')
    cmds = []

    def _popen(cmd, *a, **k):
        cmds.append(list(cmd))
        raise _Refused('no server in a test')
    monkeypatch.setattr(lc.subprocess, 'Popen', _popen)
    monkeypatch.setattr(lc, 'publish_geometry', None)
    monkeypatch.setattr(
        mc, 'read_gguf_facts',
        lambda p: qwen4_facts() if ntpath.basename(str(p)) == SHARD1 else {})
    monkeypatch.setattr('core.subprocess_safe.run_probe', lambda cmd, timeout=10.0, **k:
                        SimpleNamespace(returncode=0, stdout=HELP, stderr=''))

    def run(free_gb):
        monkeypatch.setattr(vmod, 'vram_manager', _Card(free_gb))
        cfg = LlamaConfig.__new__(LlamaConfig)
        cfg.config = {'use_gpu': True, 'server_port': _free_port()}
        cfg.config_dir = tmp_path
        cfg.config_file = tmp_path / 'llama_config.json'
        cfg.server_process = None
        cfg.installer = _Installer(exe=str(exe), model=str(model),
                                   mmproj=str(mmproj), engram=str(engram))
        cfg.api_base = ''
        cfg._save_config = lambda: True
        cfg.check_server_running = lambda port=None: False
        cfg.check_server_type = lambda port: (ServerType.NOT_RUNNING, None)
        cfg._caption_server_port = lambda: 8081
        assert cfg._do_start_server(_qwen4()) is False      # Popen refused
        return cmds[-1]
    return SimpleNamespace(run=run, engram=str(engram), mmproj=str(mmproj))


def _seq(cmd, *flags):
    i = cmd.index(flags[0])
    return cmd[i:i + len(flags)] == list(flags)


def test_the_spawn_loads_the_engram_next_to_the_projector_with_no_mtp_while_experts_are_in_ram(
        spawn):
    cmd = spawn.run(free_gb=5.0)
    assert '--cpu-moe' in cmd
    assert _seq(cmd, '--mmproj', spawn.mmproj, '--ple', spawn.engram,
                '-ot', 'per_layer_token_embd=CPU')
    assert '--spec-type' not in cmd
    assert '--embeddings' in cmd                           # no MTP, so the route stays
    # The card's non-thinking set: the server runs with thinking off.
    assert _seq(cmd, '--temp', '0.7', '--top-p', '0.8', '--top-k', '20',
                '--min-p', '0.0', '--presence-penalty', '1.5')
    assert '--no-context-shift' not in cmd


def test_the_spawn_sizes_the_context_from_what_the_gpu_holds(spawn):
    """19 GiB MoE, 5 GiB free: the whole file is negative headroom (4096); the
    2 GiB the GPU holds leaves 3 GiB."""
    cmd = spawn.run(free_gb=5.0)
    ctx = int(cmd[cmd.index('--ctx-size') + 1])
    assert ctx == derive_ctx_size(5.0, NON_EXPERT / GIB)
    assert ctx != CTX_TIERS[-1][1]


def test_the_spawn_keeps_mtp_when_the_whole_model_fits_the_gpu(spawn):
    cmd = spawn.run(free_gb=64.0)
    assert '--cpu-moe' not in cmd
    assert _seq(cmd, '--spec-type', 'draft-mtp')
    assert '--ple' in cmd


def test_derive_ctx_size_is_not_the_smallest_tier_for_a_19_gib_moe_with_5_gib_free(
        tmp_path, monkeypatch):
    model = tmp_path / SHARD1           # not on disk: its size is the registered one
    monkeypatch.setattr(vmod, 'vram_manager', _Card(5.0))
    monkeypatch.setattr(mc, 'read_gguf_facts', lambda p: qwen4_facts())
    cfg = _bare_config(None)
    in_ram = cfg._derive_ctx_size(_qwen4(), model_path=str(model), experts_in_ram=True)
    whole = cfg._derive_ctx_size(_qwen4(), model_path=str(model), experts_in_ram=False)
    assert in_ram == derive_ctx_size(5.0, NON_EXPERT / GIB) != CTX_TIERS[-1][1]
    assert whole == CTX_TIERS[-1][1]
