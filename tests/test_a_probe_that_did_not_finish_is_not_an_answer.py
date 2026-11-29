"""A voice's import probe that ran out of time says nothing about its
packages, and asking again never piles up on the reply's path.

Live 2026-11-29 06:46 IST, build #11: the app started with 2.7 GB of commit
free.  The probe of mms_tts (a side process that runs ``import
transformers``) hit its 20 s limit, the timeout was swallowed at debug level
and "not importable" was kept for the whole run: every Tamil line was
answered 503.  The same import took seconds once the start-up load had
passed, and the build before it (same packages) spoke Tamil in 2.3 s.

The first fix (ebefa008) kept nothing after an unfinished probe and was
rejected in review (rv_heard): every call then probed again and waited the
whole time (5 calls, 5 waits; 4 callers at once, 4 probes).  These drive
the real TTSEngine._can_run_backend and _torch_probe.check_backend_runnable
with only the subprocess faked (fixture after the reviewer's).  No process
is started and nothing is read from the home folder.
"""
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest


@pytest.fixture()
def eng(monkeypatch, tmp_path):
    from tts import _torch_probe as tp
    from tts import tts_engine as te
    monkeypatch.setattr(
        'integrations.channels.media.tts_router.ENGINE_REGISTRY',
        {'mms_tts': SimpleNamespace(engine_id='mms_tts', install_target='main')},
        raising=False)
    monkeypatch.setattr(tp, '_resolve_paths', lambda: True)
    monkeypatch.setattr(tp, '_tlib', str(tmp_path), raising=False)
    monkeypatch.setattr(tp.os.path, 'isdir', lambda p: True)
    monkeypatch.setattr(tp, '_backend_cache', {})
    monkeypatch.setattr(tp, '_unfinished', set())
    monkeypatch.setattr(tp, '_inflight', {})
    monkeypatch.setattr(tp, '_write_probe_err', lambda *a, **k: None)
    monkeypatch.setattr(te.TTSEngine, '_import_check_cache', {})
    monkeypatch.setattr(te, '_is_venv_backend', lambda b: False)
    monkeypatch.setattr(te, '_get_engine_capabilities', lambda b=None: {'vram_gb': 0})
    monkeypatch.setattr(te.TTSEngine, '_get_required_package',
                        lambda self, b: 'transformers')
    monkeypatch.setattr(te, '_spoke_this_session', lambda b: False)
    st = {'outcomes': [], 'default': 'timeout', 'calls': [], 'live': 0,
          'peak': 0, 'hold': None}
    lock = threading.Lock()

    def run(code, extra_argv=None, timeout=15):
        with lock:
            st['calls'].append(timeout)
            st['live'] += 1
            st['peak'] = max(st['peak'], st['live'])
            mode = st['outcomes'].pop(0) if st['outcomes'] else st['default']
        try:
            if st['hold'] is not None:
                st['hold'].wait(5)
            if mode == 'timeout':
                raise subprocess.TimeoutExpired(cmd='python', timeout=timeout)
            if mode == 'nostart':
                raise OSError(1455, 'The paging file is too small')
            ok = mode == 'ok'
            return SimpleNamespace(returncode=0 if ok else 1,
                                   stdout='OK\n' if ok else '',
                                   stderr='' if ok else 'ModuleNotFoundError')
        finally:
            with lock:
                st['live'] -= 1
    monkeypatch.setattr(tp, '_run_in_embed', run)

    def settle():
        """Wait for a background probe to end."""
        for _ in range(200):
            t = tp._inflight.get('mms_tts')
            if t is None or not t.is_alive():
                return
            time.sleep(0.01)
    return SimpleNamespace(tp=tp, te=te, st=st, settle=settle,
                           e=te.TTSEngine.__new__(te.TTSEngine))


def test_a_timeout_keeps_nothing_and_the_voice_comes_back_when_the_probe_finishes(eng):
    eng.st['outcomes'] = ['timeout', 'ok']
    assert eng.e._can_run_backend('mms_tts') is False
    assert eng.te.TTSEngine._import_check_cache == {}
    assert 'mms_tts' not in eng.tp._backend_cache
    assert eng.e._can_run_backend('mms_tts') is False     # retry started, not waited for
    eng.settle()
    assert eng.e._can_run_backend('mms_tts') is True
    assert len(eng.st['calls']) == 2
    assert eng.te.TTSEngine._import_check_cache == {'transformers': True}


def test_only_the_first_probe_is_on_the_callers_path_with_the_wait_it_always_had(eng):
    from tts.backend_venv import _IMPORT_PROBE_TIMEOUT
    eng.st['outcomes'] = ['timeout', 'ok']
    eng.e._can_run_backend('mms_tts')
    assert eng.st['calls'] == [20], 'a reply waits what it waited before'
    started = time.time()
    eng.st['hold'] = threading.Event()                   # the retry is slow
    assert eng.e._can_run_backend('mms_tts') is False
    assert time.time() - started < 1, 'the caller did not wait on the retry'
    eng.st['hold'].set()
    eng.settle()
    assert eng.st['calls'] == [20, _IMPORT_PROBE_TIMEOUT]


def test_while_it_keeps_timing_out_calls_never_stack_probes(eng):
    """Review E1: 5 calls made 5 probes, each a full wait."""
    eng.st['hold'] = threading.Event()
    first = threading.Thread(target=eng.e._can_run_backend, args=('mms_tts',))
    first.start()
    for _ in range(200):
        if eng.st['live']:
            break
        time.sleep(0.01)
    results = [eng.e._can_run_backend('mms_tts') for _ in range(5)]
    assert results == [False] * 5
    assert len(eng.st['calls']) == 1, 'one probe while one is running'
    eng.st['hold'].set()
    first.join(5)
    eng.st['hold'] = threading.Event()
    results = [eng.e._can_run_backend('mms_tts') for _ in range(5)]
    assert results == [False] * 5
    assert len(eng.st['calls']) == 2, 'one retry in the background for 5 calls'
    eng.st['hold'].set()
    eng.settle()
    assert eng.st['peak'] == 1


def test_callers_at_the_same_moment_share_one_probe(eng):
    """Review E4: 4 simultaneous calls started 4 probes."""
    eng.st['hold'] = threading.Event()
    out = []
    threads = [threading.Thread(
        target=lambda: out.append(eng.e._can_run_backend('mms_tts')))
        for _ in range(4)]
    for t in threads:
        t.start()
    time.sleep(0.2)
    eng.st['hold'].set()
    for t in threads:
        t.join(5)
    assert out == [False] * 4
    assert eng.st['peak'] == 1 and len(eng.st['calls']) == 1


def test_a_process_that_could_not_start_is_not_an_answer_either(eng):
    eng.st['outcomes'] = ['nostart', 'ok']
    assert eng.e._can_run_backend('mms_tts') is False
    assert eng.te.TTSEngine._import_check_cache == {}
    eng.e._can_run_backend('mms_tts')
    eng.settle()
    assert eng.e._can_run_backend('mms_tts') is True


def test_a_real_not_importable_is_still_kept(eng):
    eng.st['default'] = 'no'
    assert [eng.e._can_run_backend('mms_tts') for _ in range(3)] == [False] * 3
    assert len(eng.st['calls']) == 1
    assert eng.te.TTSEngine._import_check_cache == {'transformers': False}
    assert not eng.tp.probe_unfinished('mms_tts')


def test_a_voice_that_already_spoke_is_used_while_its_probe_is_unfinished(eng, monkeypatch):
    monkeypatch.setattr(eng.te, '_spoke_this_session', lambda b: True)
    eng.st['outcomes'] = ['timeout']
    eng.st['hold'] = None
    assert eng.e._can_run_backend('mms_tts') is True
    assert eng.te.TTSEngine._import_check_cache == {}
