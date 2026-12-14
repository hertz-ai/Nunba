"""A pip failure that fails the same way on every try is tried once (#273).

Owner report 08 (RTX 2060 box, 4 Dec build): melotts 0.1.1's sdist has no
requirements.txt, so ``pip install melotts`` always ends in pip's
metadata-generation-failed, and install_into_venv tried it 3 times with a
2-8 s back-off on every fresh install.  A failure pip names as one that
repeats (HARTOS model_catalog.LASTING_INSTALL_ERRORS) is tried once and
says so; a network blip is still retried.

Only the venv's interpreter and the pip runs are stood in for; the
installer's own loop runs.

    python -m pytest tests/test_a_pip_build_error_is_not_retried.py -q
"""
import subprocess

import pytest

BUILD_ERROR = (
    "  error: subprocess-exited-with-error\n"
    "  x Preparing metadata (setup.py) did not run successfully.\n"
    "error: metadata-generation-failed\n\n"
    "x Encountered error while generating package metadata.\n"
    "note: This is an issue with the package mentioned above, not pip.\n")
NETWORK_BLIP = (
    "WARNING: Retrying (Retry(total=4)) after connection broken by "
    "'ConnectionResetError(10054, 'An existing connection was forcibly closed')'\n"
    "ERROR: Could not install packages due to an OSError: "
    "('Connection aborted.', ConnectionResetError(10054))\n")


@pytest.fixture
def pip(tmp_path, monkeypatch):
    from tts import backend_venv

    pyexe = tmp_path / 'venv' / 'Scripts' / 'python.exe'
    pyexe.parent.mkdir(parents=True)
    pyexe.write_bytes(b'')
    monkeypatch.setattr(backend_venv, 'ensure_venv', lambda backend: pyexe)
    monkeypatch.setattr(backend_venv, '_venv_log_path',
                        lambda backend: tmp_path / 'logs' / f'venv_{backend}.log')
    # pip's own upgrade before the packages: it worked.
    monkeypatch.setattr(backend_venv.subprocess, 'run',
                        lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, '', ''))
    monkeypatch.setattr(backend_venv.time, 'sleep', lambda s: None)
    runs = {'stderr': '', 'calls': []}

    def _pip(pyexe_, args, timeout, si, cf):
        runs['calls'].append(list(args))
        return subprocess.CompletedProcess(args, 1, '', runs['stderr'])

    monkeypatch.setattr(backend_venv, '_pip_in_venv', _pip)
    return backend_venv, runs


def test_a_package_that_cannot_build_is_tried_once(pip):
    backend_venv, runs = pip
    runs['stderr'] = BUILD_ERROR
    ok, message = backend_venv.install_into_venv('melotts', ['melotts'])
    assert ok is False
    assert len(runs['calls']) == 1, runs['calls']
    assert 'after 1 attempt' in message, message
    assert 'metadata-generation-failed' in message, message


def test_a_network_blip_is_still_tried_three_times(pip):
    backend_venv, runs = pip
    runs['stderr'] = NETWORK_BLIP
    ok, message = backend_venv.install_into_venv('melotts', ['melotts'])
    assert ok is False
    assert len(runs['calls']) == 3, runs['calls']
    assert 'after 3 attempts' in message, message
