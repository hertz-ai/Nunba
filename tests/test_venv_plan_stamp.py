"""A voice venv built from another install plan is refreshed with the current one.

RCA 2026-11-30 (installed Nunba reinstalled over an older build): the
neutts_air, xtts_v2 and melotts venvs held what the OLD plans left (no torch
at all; transformers 5 in xtts_v2).  The new build's plans were fixed (HARTOS
#172), but a reinstall leaves ~/Documents/Nunba/data/venvs alone and nothing
compared a venv with the plan it came from.  install_into_venv now stamps the
venv (nunba_plan.json) and is_venv_healthy reports a venv whose stamp is not
the current plan's as not healthy, so the auto-install path installs the
current plan over it.
"""
import json
import time

import pytest

from tts import backend_venv as bv

BACKEND = 'xtts_v2'
PLAN = ['torch<2.9', 'transformers>=4.57,<5', 'coqui-tts']


@pytest.fixture
def venv(monkeypatch, tmp_path):
    exe = tmp_path / 'python.exe'
    exe.write_text('')
    monkeypatch.setattr(bv, 'venv_path', lambda b: tmp_path)
    monkeypatch.setattr(bv, '_python_exe_in', lambda p: exe)
    monkeypatch.setattr(bv, '_foreign_venv_reason', lambda b: None)
    monkeypatch.setattr(bv, '_current_plan', lambda b: list(PLAN))
    monkeypatch.setattr(bv, 'invoke_in_venv', lambda *a, **k: (0, '', ''))
    bv.invalidate_venv_probe_cache()
    yield tmp_path
    bv.invalidate_venv_probe_cache()


def _stamp(path, **kw):
    data = {'fingerprint': bv.plan_fingerprint(PLAN), 'ok': True, 'at': time.time()}
    data.update(kw)
    (path / bv._PLAN_STAMP).write_text(json.dumps(data), encoding='utf-8')


def test_a_venv_without_a_stamp_predates_stamping_and_is_refreshed(venv):
    assert bv.plan_is_current(BACKEND) is False
    assert bv.is_venv_healthy(BACKEND, 'TTS') is False


def test_a_venv_built_from_the_current_plan_is_healthy(venv):
    _stamp(venv)
    assert bv.plan_is_current(BACKEND) is True
    assert bv.is_venv_healthy(BACKEND, 'TTS') is True


def test_a_venv_built_from_an_older_plan_is_not(venv):
    _stamp(venv, fingerprint=bv.plan_fingerprint(['torch', 'coqui-tts']))
    assert bv.is_venv_healthy(BACKEND, 'TTS') is False


def test_a_failed_refresh_keeps_the_old_venv_usable_for_a_day(venv):
    _stamp(venv, ok=False, at=time.time() - 60)
    assert bv.is_venv_healthy(BACKEND, 'TTS') is True
    _stamp(venv, ok=False, at=time.time() - bv._FAILED_REFRESH_RETRY_S - 1)
    assert bv.plan_is_current(BACKEND) is False


def test_a_backend_without_a_plan_is_always_current(venv, monkeypatch):
    monkeypatch.setattr(bv, '_current_plan', lambda b: None)
    assert bv.plan_is_current('ig_trends') is True


def test_the_existence_check_alone_ignores_the_plan(venv):
    assert bv.is_venv_healthy(BACKEND) is True


def test_install_into_venv_stamps_what_it_ran(venv, monkeypatch):
    def fake_plan(backend, packages, timeout, gpu):
        gpu['result'] = 'gpu:cu124'
        return True, 'ok'
    monkeypatch.setattr(bv, '_install_plan', fake_plan)

    assert bv.install_into_venv(BACKEND, PLAN) == (True, 'ok')

    stamp = json.loads((venv / bv._PLAN_STAMP).read_text(encoding='utf-8'))
    assert stamp['fingerprint'] == bv.plan_fingerprint(PLAN)
    assert stamp['ok'] is True and stamp['torch'] == 'gpu:cu124'
    assert bv.is_venv_healthy(BACKEND, 'TTS') is True


def test_a_failed_install_is_stamped_as_failed(venv, monkeypatch):
    monkeypatch.setattr(bv, '_install_plan', lambda b, p, t, g: (False, 'pip failed'))
    assert bv.install_into_venv(BACKEND, PLAN)[0] is False
    stamp = json.loads((venv / bv._PLAN_STAMP).read_text(encoding='utf-8'))
    assert stamp['ok'] is False


def test_the_fingerprint_changes_with_the_plan():
    assert bv.plan_fingerprint(PLAN) != bv.plan_fingerprint(PLAN[:-1])
    assert bv.plan_fingerprint(PLAN) == bv.plan_fingerprint(list(PLAN))
