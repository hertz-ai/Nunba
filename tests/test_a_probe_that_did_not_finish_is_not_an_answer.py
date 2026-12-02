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
    monkeypatch.setattr(tp, '_first_wait', {})
    monkeypatch.setattr(tp, '_retry_after', {})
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
    # Callers that arrive while the first probe runs wait with it (review
    # of e1ee777b, R5) and start nothing of their own.
    results = []
    same_moment = [threading.Thread(
        target=lambda: results.append(eng.e._can_run_backend('mms_tts')))
        for _ in range(5)]
    for t in same_moment:
        t.start()
    time.sleep(0.2)
    assert len(eng.st['calls']) == 1, 'one probe while one is running'
    eng.st['hold'].set()
    first.join(5)
    for t in same_moment:
        t.join(5)
    assert results == [False] * 5
    assert len(eng.st['calls']) == 1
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


# -- review of e1ee777b (rv_heard): R6, R5, R2 --------------------------------

def _no_install(eng, monkeypatch):
    """Record anything the install decision would start."""
    started = []
    real = threading.Thread

    def spy(*a, **k):
        if str(k.get('name', '')).startswith('tts-probe-'):
            return real(*a, **k)
        started.append(k.get('name'))
        return SimpleNamespace(start=lambda: None, is_alive=lambda: False,
                               join=lambda *_: None)
    monkeypatch.setattr(eng.te.threading, 'Thread', spy)
    monkeypatch.setattr(eng.te.TTSEngine, '_auto_install_pending', set())
    monkeypatch.setattr(eng.te.TTSEngine, '_auto_install_failed', set())
    monkeypatch.setattr(eng.te, '_setup_failed_on_row', lambda b: False,
                        raising=False)
    return started


def test_a_probe_with_no_answer_yet_starts_no_install(eng, monkeypatch):
    """R6: after one timed-out first probe the install decision read "no
    answer for now" as "not installed" and reinstalled a voice whose
    packages were all there."""
    started = _no_install(eng, monkeypatch)
    assert eng.e._can_run_backend('mms_tts') is False     # the first probe times out
    eng.st['hold'] = threading.Event()                    # the retry is still running
    assert eng.e._try_auto_install_backend('mms_tts') is False
    assert started == [], f'an install was started: {started}'
    assert 'mms_tts' not in eng.te.TTSEngine._auto_install_pending
    eng.st['hold'].set()
    eng.settle()


def test_the_install_check_waits_for_the_answer_itself(eng):
    """R6, second half: the check after an install got None at once too."""
    assert eng.e._can_run_backend('mms_tts') is False     # timed out
    eng.st['outcomes'] = ['ok']
    assert eng.tp.answer_when_known('mms_tts', 'transformers') is True
    assert eng.tp._backend_cache['mms_tts'] is True


def test_the_install_check_says_not_known_when_nothing_finishes(eng):
    assert eng.tp.answer_when_known('mms_tts', 'transformers') is None
    assert 'mms_tts' not in eng.tp._backend_cache


def test_a_caller_during_a_first_probe_that_succeeds_gets_its_answer(eng):
    """R5: the first caller was told "importable" and one at the same
    moment was refused."""
    eng.st['default'] = 'ok'
    eng.st['hold'] = threading.Event()
    out = []
    first = threading.Thread(
        target=lambda: out.append(eng.e._can_run_backend('mms_tts')))
    first.start()
    for _ in range(200):
        if eng.st['live']:
            break
        time.sleep(0.01)
    second = threading.Thread(
        target=lambda: out.append(eng.e._can_run_backend('mms_tts')))
    second.start()
    time.sleep(0.1)
    eng.st['hold'].set()
    first.join(5)
    second.join(5)
    assert out == [True, True]
    assert len(eng.st['calls']) == 1, 'one probe for both'


def test_a_failed_retry_is_followed_by_a_pause_as_long_as_it_took(eng):
    """R2: ten calls ran ten probes back to back while the import kept
    timing out."""
    assert eng.e._can_run_backend('mms_tts') is False     # first probe, on the path
    eng.st['hold'] = threading.Event()
    assert eng.e._can_run_backend('mms_tts') is False     # starts the retry
    time.sleep(0.3)                                       # the retry takes 0.3 s
    eng.st['hold'].set()
    eng.settle()
    eng.st['hold'] = None
    probes = len(eng.st['calls'])
    assert [eng.e._can_run_backend('mms_tts') for _ in range(10)] == [False] * 10
    assert len(eng.st['calls']) == probes, 'a retry right after a failed one'
    time.sleep(0.4)
    eng.e._can_run_backend('mms_tts')
    eng.settle()
    assert len(eng.st['calls']) == probes + 1, 'no retry after the pause'


def test_the_install_check_waits_for_the_probe_not_for_the_thread_that_ran_it(eng):
    """The first probe runs on a reply thread, which goes on with its turn
    after the probe ends.  The install check joined that thread: its whole
    middle wait was spent with no probe running (rv_face2, measured)."""
    import threading
    import time
    tp = eng.tp
    turn_over = threading.Event()
    reply_thread = threading.Thread(target=lambda: turn_over.wait(6), daemon=True)
    reply_thread.start()
    probe_done = threading.Event()
    tp._inflight['mms_tts'] = reply_thread
    tp._first_wait['mms_tts'] = (probe_done, time.monotonic())   # its wait is used up

    def the_probe_ends():
        with tp._probe_lock:
            tp._inflight.pop('mms_tts', None)
            tp._first_wait.pop('mms_tts', None)
        tp._backend_cache['mms_tts'] = True
        probe_done.set()
    threading.Timer(0.3, the_probe_ends).start()
    began = time.monotonic()
    try:
        assert tp.answer_when_known('mms_tts', 'transformers') is True
        took = time.monotonic() - began
    finally:
        turn_over.set()
    assert took < 3.0, f'waited {took:.1f} s for a thread whose probe had ended'


def test_the_install_checks_own_probe_announces_its_end(eng, monkeypatch):
    """Two install checks of one voice at once: the second joined the first
    one's install thread, which lives on after its probe (rv_face2).  The
    probe an install check runs itself now carries an event, set at its end,
    which is what a waiter waits on (the test above)."""
    tp = eng.tp
    seen = []

    def probe(backend, import_name, wait):
        entry = tp._first_wait.get(backend)
        seen.append(entry)
        if len(seen) == 1:
            return None                       # the first look did not finish
        assert entry is not None and not entry[0].is_set(), 'no event while it runs'
        return True
    monkeypatch.setattr(tp, '_probe_main', probe)
    assert tp.answer_when_known('mms_tts', 'transformers') is True
    assert len(seen) == 2
    assert seen[1][0].is_set(), 'its end was not announced'
    assert 'mms_tts' not in tp._first_wait and 'mms_tts' not in tp._inflight


def test_a_reply_is_not_held_by_an_install_checks_probe(eng, monkeypatch):
    """The event carries a wait that is already used up, so a reply-path
    caller reads "no answer for now" at once."""
    import threading
    import time
    tp = eng.tp
    hold, started = threading.Event(), threading.Event()
    calls = []

    def probe(backend, import_name, wait):
        calls.append(wait)
        if len(calls) == 1:
            return None
        started.set()
        hold.wait(5)
        return True
    monkeypatch.setattr(tp, '_probe_main', probe)
    out = []
    installer = threading.Thread(
        target=lambda: out.append(tp.answer_when_known('mms_tts', 'transformers')))
    installer.start()
    try:
        assert started.wait(3)
        began = time.monotonic()
        assert tp.check_backend_runnable('mms_tts', 'transformers') is None
        assert time.monotonic() - began < 1.0
        assert len(calls) == 2, 'the reply started a probe of its own'
    finally:
        hold.set()
        installer.join(5)
    assert out == [True]
