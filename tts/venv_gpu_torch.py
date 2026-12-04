"""GPU PyTorch inside a voice engine's venv.

RCA 2026-11-30 (installed Nunba, Windows, RTX 2060, driver CUDA 12.9): the
main app runs torch 2.6.0+cu124 from ~/.nunba/site-packages (install_gpu_torch),
but every engine venv held the CPU-only torch PyPI serves on Windows
(chatterbox_turbo 2.6.0+cpu, indic_parler 2.15.0+cpu).  The venvs are
isolated from ~/.nunba/site-packages by design (core.venv_paths), and nothing
made "GPU torch" a step of an engine's own setup, so no engine ever ran on
the GPU.  One shared torch cannot serve them anyway: the engines pin
different torch versions (chatterbox ==2.6.0, neutts >=2.8, xtts <2.9).

So after an engine's plan is installed, ``swap_in_gpu_torch`` replaces a
``+cpu`` torch in that venv with the CUDA build of the SAME version (and the
same for torchaudio / torchvision when present), from the newest PyTorch
CUDA index the driver supports.  Nothing changes on a machine without an
NVIDIA GPU, on macOS, or when the venv's torch already has CUDA (Linux PyPI
wheels do).  When the swap cannot be made, or the swapped torch cannot see
the GPU, the CPU build is put back: the engine still speaks, slower.
"""
from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Callable

# PyTorch's CUDA wheel indexes, newest first, with the CUDA version each
# needs from the driver.  A torch release is on only some of them (2.6: cu118
# cu124 cu126; 2.8: cu126 cu128 cu129); pip answers "no matching
# distribution" at once for the others, and the next one is tried.
CUDA_INDEXES: tuple[tuple[str, tuple[int, int]], ...] = (
    ('cu130', (13, 0)),
    ('cu129', (12, 9)),
    ('cu128', (12, 8)),
    ('cu126', (12, 6)),
    ('cu124', (12, 4)),
    ('cu121', (12, 1)),
    ('cu118', (11, 8)),
)
TORCH_INDEX_URL = 'https://download.pytorch.org/whl/{tag}'
_TORCH_FAMILY = ('torch', 'torchaudio', 'torchvision')
_CUDA_VERSION_RE = re.compile(r'CUDA Version:\s*(\d+)\.(\d+)')

Runner = Callable[[list, int], 'subprocess.CompletedProcess']


def _hidden():
    if sys.platform != 'win32':
        return None, 0
    try:
        from tts._subprocess import hidden_startupinfo
        si, cf = hidden_startupinfo()
        return si, cf or 0
    except Exception:
        return None, 0


def _run(cmd: list, timeout: int) -> subprocess.CompletedProcess:
    si, cf = _hidden()
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          startupinfo=si, creationflags=cf)


def driver_cuda_version(run: Runner = _run) -> tuple[int, int] | None:
    """The highest CUDA version the NVIDIA driver supports, read from the
    nvidia-smi banner ("CUDA Version: 12.9"), or None without an NVIDIA
    driver."""
    try:
        r = run(['nvidia-smi'], 15)
    except Exception:
        return None
    m = _CUDA_VERSION_RE.search((r.stdout or '') if r.returncode == 0 else '')
    return (int(m.group(1)), int(m.group(2))) if m else None


def cuda_tags_for(driver: tuple[int, int]) -> list[str]:
    """The CUDA index tags this driver can run, newest first."""
    return [tag for tag, need in CUDA_INDEXES if need <= driver]


def venv_torch_versions(pyexe: str, run: Runner = _run) -> dict[str, str]:
    """{'torch': '2.6.0+cpu', 'torchaudio': ...} for what the venv holds."""
    code = (
        'import importlib.metadata as m\n'
        f'for n in {_TORCH_FAMILY!r}:\n'
        '    try: print(n, m.version(n))\n'
        '    except Exception: pass\n'
    )
    try:
        r = run([pyexe, '-c', code], 60)
    except Exception:
        return {}
    out = {}
    for line in (r.stdout or '').splitlines():
        parts = line.split()
        if len(parts) == 2:
            out[parts[0]] = parts[1]
    return out


def _sees_gpu(pyexe: str, run: Runner) -> bool:
    try:
        r = run([pyexe, '-c', 'import torch,sys; '
                 'sys.exit(0 if torch.cuda.is_available() else 3)'], 180)
    except Exception:
        return False
    return r.returncode == 0


def _pip(pyexe: str, args: list, run: Runner, log: Callable[[str], None]) -> bool:
    cmd = [pyexe, '-m', 'pip', 'install', '--no-warn-script-location', *args]
    log(f'-- gpu torch: pip install {" ".join(args)}')
    try:
        r = run(cmd, 3600)
    except subprocess.TimeoutExpired:
        log('-- gpu torch: pip timed out (3600s)')
        return False
    except Exception as exc:
        log(f'-- gpu torch: pip could not run: {type(exc).__name__}: {exc}')
        return False
    log((r.stdout or '')[-2000:] + (r.stderr or '')[-2000:])
    log(f'-- gpu torch: rc={r.returncode}')
    return r.returncode == 0


def swap_in_gpu_torch(pyexe: str,
                      log: Callable[[str], None] = lambda _m: None,
                      run: Runner = _run,
                      driver: tuple[int, int] | None | bool = False) -> str:
    """Give the venv at ``pyexe`` the CUDA build of the torch it holds.

    Returns what happened, one of:
      'no-gpu'      no NVIDIA driver (or macOS): nothing done
      'no-torch'    the venv holds no torch: nothing done
      'already-gpu' its torch is not a +cpu build: nothing done
      'gpu:<tag>'   swapped to the CUDA build from that index, and it sees the GPU
      'cpu-kept'    no CUDA build could be installed or used; the CPU build
                    is in place and the engine still runs on the CPU

    ``driver`` is the driver's CUDA version when the caller already read it
    (None meaning no driver); left False it is read here.
    """
    if sys.platform == 'darwin':
        return 'no-gpu'
    if driver is False:
        driver = driver_cuda_version(run)
    if not driver:
        return 'no-gpu'
    have = venv_torch_versions(pyexe, run)
    torch_v = have.get('torch')
    if not torch_v:
        return 'no-torch'
    if '+cpu' not in torch_v:
        return 'already-gpu'

    base = {name: v.split('+', 1)[0] for name, v in have.items()}
    pins = [f'{name}=={base[name]}' for name in _TORCH_FAMILY if name in base]
    log(f'-- gpu torch: venv holds {have}; driver supports CUDA '
        f'{driver[0]}.{driver[1]}; looking for the CUDA build of {pins}')
    for tag in cuda_tags_for(driver):
        if not _pip(pyexe, [*pins, '--index-url', TORCH_INDEX_URL.format(tag=tag),
                            '--force-reinstall', '--no-deps'], run, log):
            continue
        if _sees_gpu(pyexe, run):
            log(f'-- gpu torch: {tag} build installed and sees the GPU')
            return f'gpu:{tag}'
        log(f'-- gpu torch: {tag} build installed but torch cannot see the GPU')
        break
    # Put the CPU build back exactly as it was: the engine keeps working.
    cpu = [f'{name}=={v}' for name, v in have.items()]
    _pip(pyexe, [*cpu, '--index-url', TORCH_INDEX_URL.format(tag='cpu'),
                 '--force-reinstall', '--no-deps'], run, log)
    log('-- gpu torch: kept the CPU build')
    return 'cpu-kept'
