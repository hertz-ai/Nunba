"""A voice's import probe that ran out of time says nothing about its packages.

Live 2026-11-29 06:46 IST, build #11: the app started with 2.7 GB of commit
free.  The probe of mms_tts (a side process that runs ``import
transformers``) hit its 20 s limit, the timeout was swallowed at debug level
and "not importable" was kept for the whole run.  Every later Tamil line
logged "Voice mms_tts left out: its packages do not import ('transformers')"
and was answered 503; Hindi was read by the English voice.  The same import
in the same python-embed took seconds once the start-up load had passed, and
the build before it (same packages) spoke Tamil in 2.3 s.

No real process is started here and nothing is read from the home folder.
"""
import subprocess
from types import SimpleNamespace

import pytest


@pytest.fixture()
def probe(monkeypatch, tmp_path):
    from tts import _torch_probe as tp
    monkeypatch.setattr(
        'integrations.channels.media.tts_router.ENGINE_REGISTRY',
        {'mms_tts': SimpleNamespace(engine_id='mms_tts', install_target='main')},
        raising=False)
    monkeypatch.setattr(tp, '_resolve_paths', lambda: True)
    monkeypatch.setattr(tp, '_tlib', str(tmp_path), raising=False)
    monkeypatch.setattr(tp.os.path, 'isdir', lambda p: True)
    monkeypatch.setattr(tp, '_backend_cache', {})
    monkeypatch.setattr(tp, '_unfinished', set())
    monkeypatch.setattr(tp, '_write_probe_err', lambda *a, **k: None)
    calls = []

    def answers(*outcomes):
        queue = list(outcomes)

        def run(code, extra_argv=None, timeout=15):
            calls.append(timeout)
            outcome = queue.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return SimpleNamespace(returncode=0 if outcome else 1,
                                   stdout='OK\n' if outcome else '',
                                   stderr='' if outcome else 'ModuleNotFoundError')
        monkeypatch.setattr(tp, '_run_in_embed', run)
    return SimpleNamespace(tp=tp, answers=answers, calls=calls)


TIMEOUT = subprocess.TimeoutExpired(cmd='python', timeout=1)


def test_a_timeout_is_not_kept_and_the_next_call_asks_again(probe):
    probe.answers(TIMEOUT, True)
    assert probe.tp.check_backend_runnable('mms_tts', 'transformers') is False
    assert probe.tp.probe_unfinished('mms_tts')
    assert 'mms_tts' not in probe.tp._backend_cache
    assert probe.tp.check_backend_runnable('mms_tts', 'transformers') is True
    assert not probe.tp.probe_unfinished('mms_tts')
    assert len(probe.calls) == 2


def test_a_process_that_could_not_start_is_not_an_answer_either(probe):
    """The paging file too small for a new process (WinError 1455)."""
    probe.answers(OSError(1455, 'The paging file is too small'), True)
    assert probe.tp.check_backend_runnable('mms_tts', 'transformers') is False
    assert probe.tp.probe_unfinished('mms_tts')
    assert probe.tp.check_backend_runnable('mms_tts', 'transformers') is True


def test_a_real_import_failure_is_still_kept(probe):
    probe.answers(False)
    assert probe.tp.check_backend_runnable('mms_tts', 'transformers') is False
    assert not probe.tp.probe_unfinished('mms_tts')
    assert probe.tp._backend_cache['mms_tts'] is False
    assert probe.tp.check_backend_runnable('mms_tts', 'transformers') is False
    assert len(probe.calls) == 1, 'a real answer is not asked for twice'


def test_the_probe_waits_the_one_shared_time(probe):
    from tts.backend_venv import _IMPORT_PROBE_TIMEOUT
    probe.answers(True)
    probe.tp.check_backend_runnable('mms_tts', 'transformers')
    assert probe.calls == [_IMPORT_PROBE_TIMEOUT]


def test_the_engine_keeps_no_answer_for_a_probe_that_did_not_finish(probe, monkeypatch):
    """The engine's own saved answer is what "left out: its packages do not
    import" reads; a timeout must not land there."""
    from tts import tts_engine as te
    probe.answers(TIMEOUT)
    monkeypatch.setattr(te.TTSEngine, '_import_check_cache', {})
    monkeypatch.setattr(te, '_is_venv_backend', lambda b: False)
    assert te._probe_backend_runnable('mms_tts', 'transformers') is False
    assert te._probe_did_not_finish('mms_tts') is True
    src = open(te.__file__, encoding='utf-8').read()
    assert ('if not _ran and _probe_did_not_finish(backend):' in src
            and 'TTSEngine._import_check_cache[cache_key] = _ran' in src)
