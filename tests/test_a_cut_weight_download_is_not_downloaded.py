"""A voice whose weight download was cut is not "downloaded", and its GPU
worker is not started until the download has finished.

MEASURED 2026-11-28 on the installed build (server.log 17:57:48-18:00:52):
the catalog picked tts-chatterbox-turbo at boot, 3.8 GB of VRAM was booked,
the speech-in worker was stopped to make room, and the voice's worker began
fetching its 2 GB of weights inside its 120 s start window.  It timed out.
The Hugging Face cache held 8 of 10 files and 12 ``.incomplete`` part-files
(2.5 GB) from earlier boots: every start made a new part-file and none was
ever finished, while setup's own check called the folder "Already
downloaded".

Real _is_hf_model_cached, _download_model_weights and TTSLoader.load; faked:
the home folder (a temp one), the hub download (no network) and the worker.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import tts.package_installer as pi
from models.catalog import ModelEntry
from models.orchestrator import TTSLoader

REPO = 'ResembleAI/chatterbox-turbo'


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', staticmethod(lambda: tmp_path))
    return tmp_path / '.cache' / 'huggingface' / 'hub' / 'models--ResembleAI--chatterbox-turbo'


def _whole_file(cache, name='ve.safetensors'):
    snap = cache / 'snapshots' / '749d1c1a'
    snap.mkdir(parents=True, exist_ok=True)
    (snap / name).write_bytes(b'weights')


def _part_file(cache, name='d65cb687.b367e7e3.incomplete'):
    (cache / 'blobs').mkdir(parents=True, exist_ok=True)
    part = cache / 'blobs' / name
    part.write_bytes(b'half')
    return part


# ── what counts as downloaded ────────────────────────────────────────

def test_a_folder_with_no_file_in_it_is_not_a_download(cache):
    (cache / 'snapshots').mkdir(parents=True)
    assert pi._is_hf_model_cached(REPO) is False


def test_a_whole_snapshot_is_a_download(cache):
    _whole_file(cache)
    assert pi._is_hf_model_cached(REPO) is True


def test_a_snapshot_beside_a_cut_download_is_not_a_download(cache):
    """The live state: some files whole, one part-file left by a start that
    was killed."""
    _whole_file(cache)
    _part_file(cache)
    assert pi._is_hf_model_cached(REPO) is False


def test_a_model_never_fetched_is_not_a_download(cache):
    assert pi._is_hf_model_cached(REPO) is False


# ── setup finishes a cut download ────────────────────────────────────

def test_setup_fetches_a_cut_download_and_clears_what_the_cut_left(cache, monkeypatch):
    _whole_file(cache)
    stale = [_part_file(cache, 'a.1.incomplete'), _part_file(cache, 'a.2.incomplete')]
    fetched = []

    def hub(repo_id, **kw):
        fetched.append(repo_id)
        assert all(p.exists() for p in stale), 'cleared before the download finished'
        _whole_file(cache, 't3_turbo_v1.safetensors')
        return str(cache)

    monkeypatch.setattr(pi, '_hub_snapshot_download', hub)
    assert pi._download_model_weights('chatterbox_turbo') == (True, 'Model downloaded')
    assert fetched == [REPO]
    assert not any(p.exists() for p in stale)
    # ... and the next ask does not touch the network.
    monkeypatch.setattr(pi, '_hub_snapshot_download',
                        lambda *a, **k: pytest.fail('downloaded again'))
    assert pi._download_model_weights('chatterbox_turbo') == (True, 'Already downloaded')


def test_a_download_that_fails_leaves_the_cut_on_record(cache, monkeypatch):
    """Clearing the part-files first would leave a half snapshot that reads
    as whole for good."""
    _whole_file(cache)
    stale = _part_file(cache)

    def hub(repo_id, **kw):
        raise OSError('connection reset')

    monkeypatch.setattr(pi, '_hub_snapshot_download', hub)
    with pytest.raises(OSError):
        pi._download_model_weights('chatterbox_turbo')
    assert stale.exists()
    assert pi._is_hf_model_cached(REPO) is False


def test_a_test_run_never_reaches_the_persons_own_cache(monkeypatch):
    """No home folder given by the test: the cache is the test's tmp dir,
    so a faked download cannot clean the person's real part-files."""
    from tests.conftest import _THE_PERSONS_HOME
    assert Path.home() == _THE_PERSONS_HOME
    where = pi._hf_cache_model_dir(REPO)
    assert _THE_PERSONS_HOME / '.cache' not in where.parents
    part = where / 'blobs' / 'x.1.incomplete'
    part.parent.mkdir(parents=True)
    part.write_bytes(b'half')
    monkeypatch.setattr(pi, '_hub_snapshot_download', lambda *a, **k: str(where))
    assert pi._download_model_weights('chatterbox_turbo') == (True, 'Model downloaded')
    assert not part.exists()


def test_a_test_that_fakes_nothing_cannot_download():
    """The weights step left real: it stops at the hub, with no bytes
    fetched, instead of filling the person's cache."""
    with pytest.raises(RuntimeError, match='a test reached the Hugging Face hub'):
        pi._download_model_weights('chatterbox_turbo')


# ── the worker starts only on whole weights ──────────────────────────

def _load(weights):
    entry = ModelEntry(id='tts-chatterbox-turbo', name='Chatterbox Turbo',
                       model_type='tts', files={}, capabilities={})
    engine = MagicMock()
    engine._can_run_backend.return_value = True
    worker = SimpleNamespace(_get_or_start=MagicMock())
    remembered = []
    loader = TTSLoader()
    with patch('tts.tts_engine.TTSEngine', return_value=engine), \
            patch.object(loader, '_get_tool_worker', return_value=worker), \
            patch('tts.package_installer._download_model_weights', weights), \
            patch('tts.tts_engine._remember_setup_failure',
                  lambda backend, why: remembered.append((backend, why))):
        ok = loader.load(entry, 'gpu')
    return ok, entry, worker, remembered


def test_the_worker_starts_once_the_weights_are_whole():
    asked = []

    def weights(backend, progress_cb=None):
        asked.append(backend)
        return True, 'Already downloaded'

    ok, entry, worker, remembered = _load(weights)
    assert ok is True and entry.loaded is True
    assert asked == ['chatterbox_turbo']
    worker._get_or_start.assert_called_once()
    assert remembered == []


def test_no_worker_starts_while_the_weights_are_refused():
    need = 'needs HEVOLVE_HF_TOKEN: a Hugging Face access token for Chatterbox Turbo'
    ok, entry, worker, remembered = _load(lambda backend, progress_cb=None: (False, need))
    assert ok is False and entry.loaded is False
    worker._get_or_start.assert_not_called()
    # The row keeps the setup's own words, so a stored key brings it back.
    assert remembered == [('chatterbox_turbo', need)]
    assert entry.error == need


def test_no_worker_starts_when_the_download_fails():
    def weights(backend, progress_cb=None):
        raise OSError('connection reset')

    ok, entry, worker, remembered = _load(weights)
    assert ok is False
    worker._get_or_start.assert_not_called()
    assert remembered == [('chatterbox_turbo', 'weights download failed: connection reset')]
