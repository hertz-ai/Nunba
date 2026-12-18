"""torch_check: remember that this exact torch loaded, so a start need not test it again.

A torch whose native files are broken kills the process that imports it (0xc0000005), and
try/except cannot catch that.  So app.py imports torch in a child process first, and uses its
stub when the child dies.  Measured on the installed app, 20 Nov to 17 Dec 2026: the child
passed on 143 of 143 starts and took 5.1 s of a 28.6 s start (medians).

A pass holds for the files it was given for, and only while nothing has gone wrong since:
  * ``stamp`` covers every file a torch import loads: all of torch/lib (the loader opens each
    DLL there, so a swapped cudnn counts as much as torch_cpu), the native files beside it in
    torch/ (_C), torch/version.py, the Visual C++ runtime and the NVIDIA driver's nvcuda.dll in
    the system folder, and this build's id;
  * ``take_pass`` removes the pass before the caller imports torch, and the caller gives it
    back with ``remember_pass`` once that import returned.  A start that dies in between
    leaves no pass, so the next one runs the child.

Anything unknown, unreadable or half-written is no pass, which is the start as it was.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

_FILENAME = 'torch_check.json'

#: What the import loads from the system folder: torch's own loader asks for the runtime
#: (torch/__init__.py _load_dll_libraries), and CUDA for the driver.
_SYSTEM_FILES = ('vcruntime140.dll', 'vcruntime140_1.dll', 'msvcp140.dll', 'nvcuda.dll')


def _pass_path() -> Path:
    """Beside the boot record, by the one resolver (desktop.boot_record.record_path)."""
    from desktop.boot_record import record_path
    return record_path().with_name(_FILENAME)


def _system_dir() -> str:
    return os.path.join(os.environ['SystemRoot'], 'System32')


def _file_mark(path: str) -> list:
    """[path, size, mtime_ns], or [path, None] for a file that is not there."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return [path, None]
    return [path, st.st_size, st.st_mtime_ns]


def stamp() -> str | None:
    """The torch THIS process would import, as text to compare; None when it cannot be told.

    Only file times and sizes are read: about 65 stats, and no torch code runs.  An installed
    app has BUILD_INFO.txt; one without it would ask git here (build_identity).
    """
    spec = importlib.util.find_spec('torch')
    if spec is None or not spec.origin:
        return None
    root = os.path.dirname(spec.origin)
    lib = os.path.join(root, 'lib')
    names = sorted(os.listdir(lib))
    beside = sorted(n for n in os.listdir(root) if n.endswith(('.pyd', '.dll')))
    if not names:
        return None
    from desktop.boot_record import build_identity
    return json.dumps({
        'build': build_identity(),
        'files': [_file_mark(os.path.join(root, n)) for n in ['version.py'] + beside]
        + [_file_mark(os.path.join(lib, n)) for n in names]
        + [_file_mark(os.path.join(_system_dir(), n)) for n in _SYSTEM_FILES],
    }, sort_keys=True)


def take_pass(mark: str | None) -> bool:
    """True when ``mark`` passed before.  The pass is gone from disk when this returns."""
    path = _pass_path()
    try:
        kept = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return False
    path.unlink()
    return bool(mark) and kept == mark


def remember_pass(mark: str | None) -> None:
    """The caller's own import of the torch ``mark`` names has returned."""
    if not mark:
        return
    from core.file_cache import atomic_bytes_write   # loaded by app.py:873 already
    path = _pass_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_bytes_write(str(path), mark.encode('utf-8'))
