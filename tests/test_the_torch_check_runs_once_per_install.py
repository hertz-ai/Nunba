"""#318: a start tests torch in a child process once per torch install, not every time.

Owner, 17 Dec 2026: "startup time shd be instantaneous as per our optmisation".  The child took
5.1 s of a 28.6 s start and had passed on 143 of 143 installed starts.

app.py's own block runs here, cut from the file as written: a small torch package is really
imported, its files are real files, and the one thing faked is the child process.
"""
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

APP = (Path(__file__).resolve().parents[1] / 'app.py').read_text(encoding='utf-8')


def _block():
    start = APP.index('    _torch_safe = False\n')
    end = APP.index('    if not _torch_safe:\n        # torch partially initialized')
    return textwrap.dedent(APP[start:end])


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """An installed app with a torch, whose starts can be run one after another."""
    from desktop import boot_record, torch_check

    app_dir, site, system = tmp_path / 'app', tmp_path / 'site', tmp_path / 'system'
    lib = site / 'torch' / 'lib'
    for d in (app_dir / 'python-embed', lib, system):
        d.mkdir(parents=True)
    (app_dir / 'python-embed' / 'python.exe').write_bytes(b'')
    (site / 'torch' / '__init__.py').write_text("import os\nexec(os.environ.get('FAKE_TORCH', ''))\n")
    (site / 'torch' / 'version.py').write_text("__version__ = '2.6.0'\n")
    for name in ('torch_cpu.dll', 'cudnn64_9.dll'):
        (lib / name).write_bytes(b'one')
    (site / 'torch' / '_C.cp312-win_amd64.pyd').write_bytes(b'one')
    (system / 'nvcuda.dll').write_bytes(b'driver one')

    monkeypatch.setattr(sys, 'executable', str(app_dir / 'Nunba.exe'))
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.setattr(torch_check, '_system_dir', lambda: str(system))
    monkeypatch.setattr(boot_record, 'record_path', lambda: tmp_path / 'logs' / 'boot_record.jsonl')
    monkeypatch.setattr(boot_record, 'build_identity', lambda *a, **k: {'nunba': 'build-1'})
    monkeypatch.delenv('FAKE_TORCH', raising=False)
    kept = {k: sys.modules.pop(k) for k in list(sys.modules) if k == 'torch' or k.startswith('torch.')}

    m = SimpleNamespace(lib=lib, system=system, children=0, child_exit=0, traces=[],
                        passed=tmp_path / 'logs' / 'torch_check.json', monkeypatch=monkeypatch)

    def child(cmd, **kw):
        m.children += 1
        return SimpleNamespace(returncode=m.child_exit, stdout='2.6.0\ncuda\n', stderr='')
    monkeypatch.setattr(subprocess, 'run', child)

    def start(gate=False):
        """One start of the app.  Returns (children it ran, torch judged safe)."""
        before = m.children
        for k in [k for k in sys.modules if k == 'torch' or k.startswith('torch.')]:
            del sys.modules[k]
        scope = {'os': os, 'sys': sys, '_HERMETIC_GATE': gate, '_user_sp': str(site),
                 '_trace': m.traces.append}
        exec(compile(_block(), 'app.py', 'exec'), scope)   # noqa: S102  the app's own block
        return m.children - before, scope['_torch_safe']
    m.start = start
    yield m
    for k in [k for k in sys.modules if k == 'torch' or k.startswith('torch.')]:
        del sys.modules[k]
    sys.modules.update(kept)


def test_the_next_start_with_the_same_torch_runs_no_child(machine):
    assert machine.start() == (1, True)
    assert machine.start() == (0, True)
    assert machine.start() == (0, True)


@pytest.mark.parametrize('changed', ['torch_cpu.dll', 'cudnn64_9.dll', 'a new file',
                                     '../_C.cp312-win_amd64.pyd'])
def test_any_changed_file_of_torch_runs_the_child_again(machine, changed):
    machine.start()
    (machine.lib / changed).write_bytes(b'another build')
    assert machine.start() == (1, True)


def test_a_changed_gpu_driver_runs_the_child_again(machine):
    machine.start()
    (machine.system / 'nvcuda.dll').write_bytes(b'driver two!')
    assert machine.start() == (1, True)


def test_a_new_build_of_the_app_runs_the_child_again(machine):
    from desktop import boot_record
    machine.start()
    machine.monkeypatch.setattr(boot_record, 'build_identity', lambda *a, **k: {'nunba': 'build-2'})
    assert machine.start() == (1, True)


def test_a_start_that_died_in_the_import_runs_the_child_next_time(machine):
    machine.start()

    class Killed(BaseException):
        """The process is gone: nothing after the import runs."""
    import builtins
    machine.monkeypatch.setattr(builtins, 'Killed', Killed, raising=False)
    machine.monkeypatch.setenv('FAKE_TORCH', 'raise Killed')
    with pytest.raises(Killed):
        machine.start()
    machine.monkeypatch.delenv('FAKE_TORCH')
    machine.child_exit = 3221225477          # 0xc0000005 in the child
    assert machine.start() == (1, False)


@pytest.mark.parametrize('error', ['ImportError', 'OSError'])
def test_an_import_that_failed_is_not_remembered_as_a_pass(machine, error):
    machine.monkeypatch.setenv('FAKE_TORCH', f'raise {error}("broken")')
    machine.start()
    assert not machine.passed.exists()
    machine.monkeypatch.delenv('FAKE_TORCH')
    assert machine.start()[0] == 1


@pytest.mark.parametrize('text', ['', '{"files": [', 'null'])
def test_an_unreadable_pass_runs_the_child(machine, text):
    machine.start()
    machine.passed.write_text(text)
    assert machine.start() == (1, True)


def test_a_child_that_died_is_never_remembered(machine):
    machine.child_exit = 1
    assert machine.start() == (1, False)
    assert machine.start() == (1, False)


def test_the_build_gate_neither_reads_nor_writes_a_pass(machine):
    assert machine.start(gate=True) == (1, True)
    assert not machine.passed.exists()
    machine.start()
    kept = machine.passed.read_text()
    assert machine.start(gate=True) == (1, True)
    assert machine.passed.read_text() == kept


def test_a_helper_that_breaks_leaves_the_start_as_it_was_and_says_why(machine):
    from desktop import torch_check
    machine.start()

    def broken():
        raise RuntimeError('no resolver')
    machine.monkeypatch.setattr(torch_check, 'stamp', broken)
    assert machine.start() == (1, True)
    assert any('no resolver' in t for t in machine.traces)


def test_source_guard_the_installer_ships_the_helper():
    setup = (Path(__file__).resolve().parents[1] / 'scripts' / 'setup_freeze_nunba.py').read_text(encoding='utf-8')
    assert '"desktop.torch_check"' in setup
