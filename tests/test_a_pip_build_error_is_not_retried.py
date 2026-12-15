"""A pip failure that fails the same way on every try is tried once (#273).

Owner report 08 (RTX 2060 box, 4 Dec build): melotts 0.1.1's sdist has no
requirements.txt, so ``pip install melotts`` always ends "Failed to build
'melotts' when getting requirements to build wheel" (63 tries in this
machine's venv_melotts.log), and install_into_venv tried it 3 times with a
2-8 s back-off on every fresh install.  A failure pip names as one that
repeats (HARTOS model_catalog.LASTING_INSTALL_ERRORS) is tried once and
says so; a network blip is still retried.

Only the venv's interpreter and the pip runs are stood in for; the
installer's own loop runs.

    python -m pytest tests/test_a_pip_build_error_is_not_retried.py -q
"""
import subprocess

import pytest

# pip's real output, cut from this machine's logs by rv_273 (user name
# replaced): the melotts install (venv_melotts.log, 14 Dec 10:54) and an
# install while the index was unreachable (venv_chatterbox_turbo.log, DNS
# down), whose last line is "No matching distribution found".
BUILD_ERROR = 'Collecting melotts\n  Using cached melotts-0.1.1.tar.gz (4.6 MB)\n  Installing build dependencies: started\n  Installing build dependencies: finished with status \'done\'\n  Getting requirements to build wheel: started\n  Getting requirements to build wheel: finished with status \'error\'\n  error: subprocess-exited-with-error\n  \n  Getting requirements to build wheel did not run successfully.\n  exit code: 1\n  \n  [21 lines of output]\n  Traceback (most recent call last):\n    File "F:\\NunbaModels\\venvs\\melotts\\Lib\\site-packages\\pip\\_vendor\\pyproject_hooks\\_in_process\\_in_process.py", line 406, in <module>\n      main()\n    File "F:\\NunbaModels\\venvs\\melotts\\Lib\\site-packages\\pip\\_vendor\\pyproject_hooks\\_in_process\\_in_process.py", line 381, in main\n      json_out["return_val"] = hook(**hook_input["kwargs"])\n                               ^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n    File "F:\\NunbaModels\\venvs\\melotts\\Lib\\site-packages\\pip\\_vendor\\pyproject_hooks\\_in_process\\_in_process.py", line 149, in get_requires_for_build_wheel\n      return hook(config_settings)\n             ^^^^^^^^^^^^^^^^^^^^^\n    File "F:\\NunbaModels\\venvs\\melotts\\Lib\\site-packages\\setuptools\\build_meta.py", line 333, in get_requires_for_build_wheel\n      return self._get_build_requires(config_settings, requirements=[])\n             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n    File "F:\\NunbaModels\\venvs\\melotts\\Lib\\site-packages\\setuptools\\build_meta.py", line 301, in _get_build_requires\n      self.run_setup()\n    File "F:\\NunbaModels\\venvs\\melotts\\Lib\\site-packages\\setuptools\\build_meta.py", line 520, in run_setup\n      super().run_setup(setup_script=setup_script)\n    File "F:\\NunbaModels\\venvs\\melotts\\Lib\\site-packages\\setuptools\\build_meta.py", line 317, in run_setup\n      exec(code, locals())  # noqa: S102 # exec is intentional here\n      ^^^^^^^^^^^^^^^^^^^^\n    File "<string>", line 7, in <module>\n  FileNotFoundError: [Errno 2] No such file or directory: \'C:\\\\Users\\\\user0\\\\AppData\\\\Local\\\\Temp\\\\pip-install-vmwb6y2q\\\\melotts_6ec2343cce2d4058a3f875c9d3ee2225\\\\requirements.txt\'\n  [end of output]\n  \n  note: This error originates from a subprocess, and is likely not a problem with pip.\nERROR: Failed to build \'melotts\' when getting requirements to build wheel\n'
NETWORK_BLIP = 'WARNING: Retrying (Retry(total=4, connect=None, read=None, redirect=None, status=None)) after connection broken by \'NameResolutionError("HTTPSConnection(host=\'pypi.org\', port=443): Failed to resolve \'pypi.org\' ([Errno 11001] getaddrinfo failed)")\': /simple/huggingface-hub/\nWARNING: Retrying (Retry(total=3, connect=None, read=None, redirect=None, status=None)) after connection broken by \'NameResolutionError("HTTPSConnection(host=\'pypi.org\', port=443): Failed to resolve \'pypi.org\' ([Errno 11001] getaddrinfo failed)")\': /simple/huggingface-hub/\nWARNING: Retrying (Retry(total=2, connect=None, read=None, redirect=None, status=None)) after connection broken by \'NameResolutionError("HTTPSConnection(host=\'pypi.org\', port=443): Failed to resolve \'pypi.org\' ([Errno 11001] getaddrinfo failed)")\': /simple/huggingface-hub/\nWARNING: Retrying (Retry(total=1, connect=None, read=None, redirect=None, status=None)) after connection broken by \'NameResolutionError("HTTPSConnection(host=\'pypi.org\', port=443): Failed to resolve \'pypi.org\' ([Errno 11001] getaddrinfo failed)")\': /simple/huggingface-hub/\nWARNING: Retrying (Retry(total=0, connect=None, read=None, redirect=None, status=None)) after connection broken by \'NameResolutionError("HTTPSConnection(host=\'pypi.org\', port=443): Failed to resolve \'pypi.org\' ([Errno 11001] getaddrinfo failed)")\': /simple/huggingface-hub/\nERROR: Could not find a version that satisfies the requirement huggingface_hub<0.29.0,>=0.27.0 (from versions: none)\nERROR: No matching distribution found for huggingface_hub<0.29.0,>=0.27.0\n'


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
    assert 'when getting requirements to build wheel' in message, message


def test_an_unreachable_index_is_still_tried_three_times(pip):
    backend_venv, runs = pip
    runs['stderr'] = NETWORK_BLIP
    ok, message = backend_venv.install_into_venv('melotts', ['melotts'])
    assert ok is False
    assert len(runs['calls']) == 3, runs['calls']
    assert 'after 3 attempts' in message, message
