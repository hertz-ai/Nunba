"""stop_caption_server stops the 0.8B on its PORT, not only a process this
LlamaConfig instance spawned.

Measured 2026-11-29 15:57 IST: an unload of vlm-qwen08b logged "VisionService
stopped" and :8081 kept serving.  Every caller builds its own LlamaConfig()
(the boot thread, the event subscriber, the loader), so a stop that knew only
self._caption_process stopped nothing when another instance had started the
server (design face_pauses_captions_on_8gb, review rv_facecap item 2).

These drive the REAL stop_caption_server with only the socket table and the
process handle stubbed.  They need HARTOS (core.resource_governor, the one
reader of the socket table), put on the path below where tests/hartos_root.py
finds it.

    python -m pytest tests/test_caption_server_stop_by_port.py -q
"""
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

_NUNBA = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _NUNBA not in sys.path:
    sys.path.insert(0, _NUNBA)
# The one rule for where HARTOS is (tests/hartos_root.py).
from tests.hartos_root import hartos_root  # noqa: E402

_HARTOS = hartos_root()
if _HARTOS and _HARTOS not in sys.path:
    sys.path.insert(0, _HARTOS)

psutil = pytest.importorskip('psutil')
pytest.importorskip('core.resource_governor')
from llama.llama_config import LlamaConfig  # noqa: E402

CAPTION, MAIN = 8081, 8082


def _cfg(tmp_path):
    """A fresh LlamaConfig, as every caller builds one, with no process of its
    own and without __init__'s installer work."""
    cfg = LlamaConfig.__new__(LlamaConfig)
    cfg.config_dir = tmp_path
    cfg.config = {'server_port': MAIN}
    cfg._get_vram_manager = lambda: None
    return cfg


def _listener(pid):
    return SimpleNamespace(pid=pid, status='LISTEN', laddr=SimpleNamespace(port=CAPTION))


def _process(name):
    p = MagicMock()
    p.name.return_value = name
    return p


@pytest.fixture(autouse=True)
def _ports(monkeypatch, tmp_path):
    monkeypatch.delenv('HEVOLVE_VLM_CAPTION_PORT', raising=False)
    monkeypatch.setattr(LlamaConfig, '_caption_server_port', staticmethod(lambda: CAPTION))
    # _write_caption_status also writes ~/.trueflow/caption_server_status.json:
    # never the real one from a test.
    import llama.llama_config as lc
    monkeypatch.setattr(lc, 'home_dir', lambda: tmp_path / 'home')


def test_a_server_another_instance_started_is_stopped_on_its_port(tmp_path):
    server = _process('llama-server.exe')
    with patch('core.resource_governor._listen_rows', return_value=[_listener(4242)]) as rows, \
            patch('psutil.Process', return_value=server) as proc:
        _cfg(tmp_path).stop_caption_server()

    rows.assert_called_once_with((CAPTION,))
    proc.assert_called_once_with(4242)
    assert server.terminate.called, 'the caption server another instance started kept running'
    status = (tmp_path / 'caption_server_status.json').read_text()
    assert '"running": false' in status


def test_something_else_on_the_port_is_left_running(tmp_path):
    other = _process('python.exe')
    with patch('core.resource_governor._listen_rows', return_value=[_listener(5151)]), \
            patch('psutil.Process', return_value=other):
        _cfg(tmp_path).stop_caption_server()

    assert not other.terminate.called and not other.kill.called, (
        'a process that is not a llama-server was stopped')


def test_the_main_models_port_is_never_stopped(tmp_path):
    with patch('core.resource_governor._listen_rows') as rows, \
            patch('psutil.Process') as proc:
        _cfg(tmp_path).stop_caption_server(port=MAIN)

    assert not rows.called and not proc.called, 'a stop aimed at the main model went ahead'


def test_an_unreadable_socket_table_stops_nothing(tmp_path):
    with patch('core.resource_governor._listen_rows', side_effect=RuntimeError('no psutil')), \
            patch('psutil.Process') as proc:
        _cfg(tmp_path).stop_caption_server()

    assert not proc.called


def test_a_process_this_instance_spawned_is_still_stopped_directly(tmp_path):
    cfg = _cfg(tmp_path)
    own = MagicMock(pid=777)
    cfg._caption_process = own
    with patch('core.resource_governor._listen_rows') as rows:
        cfg.stop_caption_server()

    assert own.terminate.called
    assert not rows.called, 'the socket table was read for a process this instance owns'
