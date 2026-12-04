"""
Rebuild python-embed with Python 3.12 to match the cx_Freeze runtime.

The old python-embed uses Python 3.10.11, but cx_Freeze builds with Python 3.12.6.
All .pyd extensions compiled for cp310 fail to load on the 3.12 runtime -> torch
(and everything else with C extensions) is broken in the bundled Nunba app.

Atomic forward-only build:
  All work happens inside ``python-embed.building/`` (the scratch dir).
  The live ``python-embed/`` tree is never touched until the very last
  step — an atomic rename that ONLY runs after every install + every
  verification has passed.  On any failure the scratch dir is preserved
  for forensics and the live tree is left exactly as it was, so the
  build process never ships a half-finished python-embed.  The script
  exits non-zero on failure, and ``scripts/build.py`` aborts the build
  rather than packaging a stale or broken bundle.

  No backup / restore step.  Recovery is forward-only: re-run after
  fixing the underlying error.

Usage:
    python rebuild_python_embed.py             # full rebuild (default)
    python rebuild_python_embed.py --overlay-only
        # apply venv + ensurepip + launcher overlay to the existing
        # python-embed/ in place — useful when deps are unchanged
        # but the overlay is missing.

This script:
1. Prepares the scratch dir (deletes any leftover from a prior failed run)
2. Downloads Python 3.12 embeddable zip from python.org -> scratch
3. Extracts to scratch
3b. Overlays venv + ensurepip + launcher binaries onto scratch
4. Configures ._pth + creates Lib/site-packages in scratch
5. Installs pip via get-pip.py into scratch
6. Installs all packages from deps.py into scratch
7. Installs HevolveAI (Embodied Continual Learner With Hiveintelligence)
   then hart-backend, then writes sitecustomize.py into scratch
8. Verifies torch + torch._C + every HevolveAI Cython submodule load.
   ANY failure here aborts the rebuild (scratch retained, live tree
   untouched).
9. Atomic swap: rename live python-embed -> .discard, scratch -> live,
   then delete .discard.  Only reached if every prior step succeeded.
"""

import argparse
import datetime
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

# --- Config ---
SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(SCRIPTS_DIR)
# Atomic rebuild model: build into a scratch dir, atomic-swap into the
# live location only after end-to-end verification succeeds.  EMBED_DIR
# below points at the SCRATCH dir during rebuild — every helper that
# writes into "python-embed" goes into the scratch tree.  EMBED_DIR_FINAL
# is the canonical install location used by build.py + the cx_Freeze
# build.  --overlay-only mode points EMBED_DIR at the live tree because
# it patches in place (no atomic swap needed for a tiny <10MB overlay).
EMBED_DIR_FINAL = os.path.join(PROJECT_DIR, "python-embed")
EMBED_DIR = EMBED_DIR_FINAL + ".building"
# Snapshot of a previously-working python-embed kept around when a
# rebuild detects the live tree is broken.  Suffix is the date the
# rescue snapshot was taken.  No automatic restore is performed —
# operator copies it back manually if the new build misbehaves.  The
# dir-name pattern is asserted by tests/test_rebuild_python_embed.py
# (must start with PROJECT_DIR + contain 'backup' lower-cased).
BACKUP_DIR = os.path.join(PROJECT_DIR, "python-embed-backup")
REQUIREMENTS_FILE = os.path.join(SCRIPTS_DIR, "python-embed-requirements.txt")
HARTOS_BACKEND_SRC = os.path.join(PROJECT_DIR, "hartos_backend_src")


def _resolve_sibling_repo(name: str) -> str:
    """Locate a sibling repo that may live in either canonical layout:

      1. ``<parent>/<name>``                 — the developer / Linux/macOS
                                               CI symlink layout (matches
                                               ``ln -sf $GITHUB_WORKSPACE/_deps/<name> ../<name>``)
      2. ``<PROJECT_DIR>/_deps/<name>``      — the Windows CI fallback when
                                               the symlink/junction step
                                               silently fails (mklink /J +
                                               cygpath quoting on Windows
                                               GHA runners; documented in
                                               .github/workflows/build.yml
                                               "Link sibling repos")

    Returns whichever exists first; falls back to (1) if neither exists,
    so unchanged callers keep getting the same path they always did.

    Single-writer per the unification reuse contract: this helper is the
    canonical way to resolve sibling-repo paths from build scripts.  If
    a future call site needs a third layout, extend this function — do
    NOT inline ``os.path.join(os.path.dirname(PROJECT_DIR), name)`` ad
    hoc.
    """
    primary = os.path.join(os.path.dirname(PROJECT_DIR), name)
    if os.path.isdir(primary):
        return primary
    fallback = os.path.join(PROJECT_DIR, "_deps", name)
    if os.path.isdir(fallback):
        return fallback
    return primary  # legacy default; caller guards via os.path.isdir() anyway


HEVOLVEAI_SRC = _resolve_sibling_repo("hevolveai")
LLM_LANGCHAIN_SRC = _resolve_sibling_repo("HARTOS")


#: Step 8's hart-backend canary: the post-2026-08-30 layout, and only that.
#: `core` imports clean and fast (see the canary's comment in step 8);
#: `hartos` is the implementation package that layout introduced, weightless
#: on import by design (hartos/__init__.py); a top-level `create_recipe` is
#: the pre-08-30 flat layout, which only a stale source such as the gpt4.1
#: clone still ships. Run by the EMBED's own python, so it reads the embed's
#: site-packages -- the files that ship -- not a pip log line.
HART_BACKEND_CANARY = (
    "import core, hartos, importlib.util as u; "
    "assert u.find_spec('create_recipe') is None, "
    "'pre-2026-08-30 flat layout: a top-level create_recipe is installed'; "
    "print('hart-backend OK (post-08-30 layout)')"
)


def _hart_backend_source():
    """The HARTOS tree step 7b installs into python-embed, or None.

    The sibling repo first: it is what build.py syncs over the embed
    afterwards and what setup_freeze_nunba.py takes HARTOS's packages from.
    hartos_backend_src is only a fallback. build.py clones it when its own
    install from the sibling fails, from the fixed HEVOLVE_BRANCH, and it can
    be months behind. Measured 2026-09-14: the clone was gpt4.1 at 3e9d4d2
    (2026-04-23), still in the pre-2026-08-30 flat layout with
    create_recipe.py and the rest at its root. Installed first, it would
    have put those April modules back into a fresh python-embed.

    Each must be INSTALLABLE (pyproject.toml present), not merely exist: a
    partly removed clone (shutil.rmtree(ignore_errors=True) cannot delete a
    locked .git pack on Windows) otherwise makes pip fail with "Neither
    setup.py nor pyproject.toml found".
    """
    for src in (LLM_LANGCHAIN_SRC, HARTOS_BACKEND_SRC):
        if os.path.isfile(os.path.join(src, 'pyproject.toml')):
            return src
    return None


#: The directory check the hook applies to anything outside the user's
#: profile (tts/_private_dir.py), embedded verbatim: the hook runs before the
#: worker has an import path to it, and one source means the parent and every
#: worker answer the same question the same way.
_PRIVATE_DIR_SOURCE_PATH = os.path.join(PROJECT_DIR, "tts", "_private_dir.py")
with open(_PRIVATE_DIR_SOURCE_PATH, encoding="utf-8") as _f:
    _PRIVATE_DIR_SOURCE = _f.read()

#: The hook python-embed runs at every interpreter start (step 7c).  Every
#: worker Nunba spawns on python-embed (core.venv_paths.venv_creator_python)
#: gets its sys.path and DLL search path from here, so this is the one owner
#: of "what the worker can load from ~/.nunba/site-packages".  build.py also
#: writes it on every build (write_sitecustomize), not only on a full rebuild.
_SITECUSTOMIZE_HEAD = '''"""sitecustomize.py — auto-runs at Python startup via site.py.

Injects ~/.nunba/site-packages at the FRONT of sys.path so that gpu_worker
subprocesses spawned by the frozen Nunba app can see the real CUDA torch,
numpy, transformers deps, etc. that get installed there at runtime by
install_gpu_torch().

python-embed uses a `_pth` file which disables PYTHONPATH processing,
so environment-based injection doesn't work — we have to modify sys.path
from within Python itself. sitecustomize is the standard CPython hook.

The D: drive site (where install_gpu_torch goes when C: is full) is used
only when it is private to this user (is_private_dir, embedded below from
tts/_private_dir.py), and then AFTER the home site, never ahead of it.

Also appends the cx_Freeze lib/ directory as a last-resort fallback for
deps that happen to be bundled there but not in python-embed.
"""

# -- tts/_private_dir.py, embedded --
'''

_SITECUSTOMIZE_BODY = '''
# -- the hook --
import os
import sys


def _inject_path(path, front=True):
    if os.path.isdir(path) and path not in sys.path:
        if front:
            sys.path.insert(0, path)
        else:
            sys.path.append(path)


_home = os.path.expanduser("~")
_nunba_sp = os.path.join(_home, ".nunba", "site-packages")
_inject_path(_nunba_sp, front=True)
_sites = [_nunba_sp]

# CUDA torch may live on D: when C: is too small (install_gpu_torch falls
# back there on ENOSPC).  A folder at a drive root is writable by every
# authenticated user unless it was made private, and whatever is here runs
# in every worker, so it is used only when both levels are private, and it
# goes AFTER the home site.
_nunba_root_d = os.path.join("D:\\\\", ".nunba")
_nunba_sp_d = os.path.join(_nunba_root_d, "site-packages")
if (os.path.isdir(_nunba_sp_d) and _nunba_sp_d not in sys.path
        and is_private_dir(_nunba_root_d) and is_private_dir(_nunba_sp_d)):
    _at = sys.path.index(_nunba_sp) + 1 if _nunba_sp in sys.path else 0
    sys.path.insert(_at, _nunba_sp_d)
    _sites.append(_nunba_sp_d)

if sys.platform == "win32":
    # The CUDA runtime install_gpu_ctranslate2 pip-installs here
    # (nvidia-cublas-cu12, nvidia-cudnn-cu12).  faster-whisper's engine,
    # ctranslate2, loads cuBLAS with a plain LoadLibrary, which searches PATH;
    # without these dirs a box whose torch/lib carries no cuBLAS cannot decode
    # on the GPU even after the install succeeded.  Prepended BEFORE torch/lib
    # below, so torch/lib stays ahead on PATH and a DLL it already supplies
    # still resolves from it.  Walked in reverse so the home site's dirs end
    # up ahead of the D: site's.
    for _sp in reversed(_sites):
        for _cuda in ("cublas", "cudnn"):
            _cuda_bin = os.path.join(_sp, "nvidia", _cuda, "bin")
            if os.path.isdir(_cuda_bin):
                try:
                    os.add_dll_directory(_cuda_bin)
                except (OSError, AttributeError):
                    pass
                os.environ["PATH"] = _cuda_bin + os.pathsep + os.environ.get("PATH", "")

    for _sp in _sites:
        _torch_lib = os.path.join(_sp, "torch", "lib")
        if os.path.isdir(_torch_lib):
            try:
                os.add_dll_directory(_torch_lib)
            except (OSError, AttributeError):
                pass
            os.environ["PATH"] = _torch_lib + os.pathsep + os.environ.get("PATH", "")
            break  # first found wins

# cx_Freeze lib/ — only present inside frozen Nunba build
_self = os.path.dirname(os.path.abspath(__file__))
_embed_dir = os.path.dirname(os.path.dirname(_self))
_app_dir = os.path.dirname(_embed_dir)
_lib_dir = os.path.join(_app_dir, "lib")
_inject_path(_lib_dir, front=False)
'''

SITECUSTOMIZE_SOURCE = (_SITECUSTOMIZE_HEAD + _PRIVATE_DIR_SOURCE
                        + _SITECUSTOMIZE_BODY)


def write_sitecustomize(site_packages_dir):
    """Write SITECUSTOMIZE_SOURCE as <site_packages_dir>/sitecustomize.py and
    return its path."""
    path = os.path.join(site_packages_dir, "sitecustomize.py")
    with open(path, "w", encoding="utf-8") as f:
        f.write(SITECUSTOMIZE_SOURCE)
    return path

# Import version + deps from centralized deps.py
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)
from deps import EMBED_DEPS, PYTHON_EMBED_VERSION, TORCH_INDEX_URL, get_embed_install_list, get_torch_spec

PY_VERSION = PYTHON_EMBED_VERSION
PY_EMBED_URL = f"https://www.python.org/ftp/python/{PY_VERSION}/python-{PY_VERSION}-embed-amd64.zip"
PY_GETPIP_URL = "https://bootstrap.pypa.io/get-pip.py"


def step(msg):
    print(f"\n{'='*60}\n  {msg}\n{'='*60}")


def _overlay_venv_and_ensurepip():
    """Restore venv + ensurepip + their launcher .exe files in the
    embeddable distribution.

    The python.org Windows embeddable distribution intentionally
    strips three things needed for `python -m venv` to work:

      1. ``Lib/venv/`` — the venv module itself
      2. ``Lib/ensurepip/`` — bootstraps pip into a new venv
      3. ``venvlauncher.exe`` + ``venvwlauncher.exe`` — Windows
         redirector binaries that the venv module copies into the
         new venv as its ``python.exe`` / ``pythonw.exe``

    Without them, runtime venv creation fails:
      - Without (1):  ``No module named venv.__main__``
      - Without (1)+(2):  venv module imports but `ensurepip` errors on
        ``--with-pip`` (default)
      - Without (3):  venv creates structure then errors out:
        ``Unable to copy 'venvlauncher.exe'`` and the new venv has
        no ``python.exe``.

    Source for (1)+(2): python.org's source tarball (pure-Python,
    version-locked, ZIP-extractable on every OS).
    Source for (3): NuGet ``python`` package — Microsoft's official
    redistribution of the regular Windows install as a portable ZIP.
    Same version, same launcher binaries the regular installer ships.

    Total overlay size: ~6 MB (mostly the pip+setuptools wheels in
    ``ensurepip/_bundled/`` and the two launcher binaries).

    Verified post-overlay by:
      a. ``python.exe -m venv --help`` exits 0 (module reachable)
      b. ``python.exe -m venv --without-pip <tmp>`` produces a
         ``python.exe`` inside ``<tmp>/Scripts/`` (launcher reachable)
    """
    with tempfile.TemporaryDirectory() as tmp:
        # ---- Part 1: Lib/venv + Lib/ensurepip from source tarball ----
        src_url = f"https://www.python.org/ftp/python/{PY_VERSION}/Python-{PY_VERSION}.tgz"
        print(f"  Source tarball: {src_url}")
        tgz_path = os.path.join(tmp, "python-source.tgz")
        urllib.request.urlretrieve(src_url, tgz_path)
        size_mb = os.path.getsize(tgz_path) / 1e6
        print(f"  Downloaded: {size_mb:.1f} MB")

        prefix = f"Python-{PY_VERSION}/Lib/"
        wanted_pkgs = ("venv", "ensurepip")
        with tarfile.open(tgz_path, "r:gz") as tf:
            members = [
                m for m in tf.getmembers()
                if any(m.name.startswith(f"{prefix}{p}/") for p in wanted_pkgs)
                or m.name in {f"{prefix}{p}.py" for p in wanted_pkgs}
            ]
            if not members:
                raise RuntimeError(
                    f"venv/ensurepip not found inside {src_url} — "
                    f"PY_VERSION={PY_VERSION} may be wrong"
                )
            tf.extractall(tmp, members=members)  # noqa: S202 — source is python.org tarball verified by URL pin + filtered member list

        src_lib = os.path.join(tmp, f"Python-{PY_VERSION}", "Lib")
        dst_lib = os.path.join(EMBED_DIR, "Lib")
        os.makedirs(dst_lib, exist_ok=True)

        for pkg in wanted_pkgs:
            src_pkg = os.path.join(src_lib, pkg)
            dst_pkg = os.path.join(dst_lib, pkg)
            if not os.path.isdir(src_pkg):
                raise RuntimeError(
                    f"missing {pkg}/ in extracted source under {src_lib}"
                )
            if os.path.isdir(dst_pkg):
                shutil.rmtree(dst_pkg)
            shutil.copytree(src_pkg, dst_pkg)
            file_count = sum(len(files) for _, _, files in os.walk(dst_pkg))
            byte_count = sum(
                os.path.getsize(os.path.join(r, f))
                for r, _, files in os.walk(dst_pkg)
                for f in files
            )
            print(f"  Overlaid Lib/{pkg}/ — {file_count} files, "
                  f"{byte_count / 1e6:.1f} MB")

        # ---- Part 2: venvlauncher.exe + venvwlauncher.exe from NuGet ----
        # NuGet's "python" package is Microsoft's official redistribution
        # of the regular Windows install as a portable ZIP; it includes
        # the launcher .exe files that the embeddable strips.  URL is
        # stable across versions (just swap the version segment).
        nuget_url = f"https://globalcdn.nuget.org/packages/python.{PY_VERSION}.nupkg"
        print(f"  NuGet package: {nuget_url}")
        nupkg_path = os.path.join(tmp, "python.nupkg")
        try:
            urllib.request.urlretrieve(nuget_url, nupkg_path)
        except Exception as e:
            raise RuntimeError(
                f"failed to download NuGet python package from {nuget_url}: "
                f"{e!r}"
            ) from e
        size_mb = os.path.getsize(nupkg_path) / 1e6
        print(f"  Downloaded: {size_mb:.1f} MB")

        # Python 3.12+ venv looks for the launcher at
        # ``Lib/venv/scripts/nt/{python,pythonw}.exe`` first
        # (CPython 3.12.6 source: Lib/venv/__init__.py:284-287), then
        # falls back to legacy ``<base>/venvlauncher.exe``.  We use the
        # modern path so a venv create succeeds without leaning on the
        # fallback. NuGet's regular Python install ships the launcher
        # templates at exactly that relative path under tools/.
        launcher_arc_to_local = {
            "tools/Lib/venv/scripts/nt/python.exe":
                os.path.join("Lib", "venv", "scripts", "nt", "python.exe"),
            "tools/Lib/venv/scripts/nt/pythonw.exe":
                os.path.join("Lib", "venv", "scripts", "nt", "pythonw.exe"),
        }
        with zipfile.ZipFile(nupkg_path) as zf:
            for arc_name, local_path in launcher_arc_to_local.items():
                try:
                    member = zf.getinfo(arc_name)
                except KeyError:
                    raise RuntimeError(
                        f"{arc_name} not found in NuGet python "
                        f"{PY_VERSION}; package layout may have changed"
                    )
                dst_full = os.path.join(EMBED_DIR, local_path)
                os.makedirs(os.path.dirname(dst_full), exist_ok=True)
                with zf.open(member) as src, open(dst_full, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                size_kb = os.path.getsize(dst_full) / 1024
                print(f"  Overlaid {local_path} — {size_kb:.0f} KB")

    # Verify the overlay end-to-end.  Two checks:
    #   (a) the venv module is reachable (--help exits 0)
    #   (b) creating an actual venv produces a working python.exe.
    # Catching both protects against a partial overlay where the .py
    # modules land but the launchers don't (or vice versa).
    py_exe = os.path.join(EMBED_DIR, "python.exe")
    print(f"  Verifying (a): {py_exe} -m venv --help ...")
    result = subprocess.run(
        [py_exe, "-m", "venv", "--help"],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"venv module verification failed (rc={result.returncode})\n"
            f"  stdout: {(result.stdout or '')[:300]}\n"
            f"  stderr: {(result.stderr or '')[:300]}"
        )

    with tempfile.TemporaryDirectory() as smoke_tmp:
        smoke_venv = os.path.join(smoke_tmp, "smoke_venv")
        print(f"  Verifying (b): {py_exe} -m venv --without-pip {smoke_venv}")
        result2 = subprocess.run(
            [py_exe, "-m", "venv", "--without-pip", smoke_venv],
            capture_output=True, text=True, timeout=60,
        )
        smoke_py = os.path.join(smoke_venv, "Scripts", "python.exe")
        if result2.returncode != 0 or not os.path.isfile(smoke_py):
            raise RuntimeError(
                f"venv launcher verification failed (rc={result2.returncode})\n"
                f"  stdout: {(result2.stdout or '')[:300]}\n"
                f"  stderr: {(result2.stderr or '')[:300]}\n"
                f"  smoke venv python.exe present? {os.path.isfile(smoke_py)}"
            )
    print("  OK: venv module + launcher overlay verified end-to-end")


def run(cmd, check=True, **kwargs):
    """Run a subprocess and raise on non-zero rc unless ``check=False``.

    Forward-only rebuild: install steps must NOT cascade silently.  A
    failed pip install is the difference between a working python-embed
    and a half-baked one that would later fail in cx_Freeze with the
    real cause buried under hundreds of lines of import errors.  Default
    behavior is "raise immediately" so the surrounding try/except in
    main() catches the failure, prints the postscript, and exits clean.

    Use ``check=False`` for verification-style calls where the caller
    inspects ``result.returncode`` itself (e.g. probing whether torch
    loads, listing installed packages).
    """
    print(f"  > {' '.join(cmd) if isinstance(cmd, list) else cmd}")
    # Force packages to install INTO python-embed, not user site-packages.
    # Without this, pip sees packages in AppData\Roaming\Python\Python312\
    # and skips them, leaving python-embed empty.
    env = kwargs.pop('env', None) or os.environ.copy()
    env['PYTHONNOUSERSITE'] = '1'
    result = subprocess.run(cmd, env=env, **kwargs)
    if result.returncode != 0:
        _cmd_str = ' '.join(cmd) if isinstance(cmd, list) else cmd
        print(f"  FAILED (exit code {result.returncode}): {_cmd_str}")
        if hasattr(result, 'stderr') and result.stderr:
            print(f"  stderr: {result.stderr[:500]}")
        if check:
            raise subprocess.CalledProcessError(
                result.returncode, cmd,
                output=getattr(result, 'stdout', None),
                stderr=getattr(result, 'stderr', None),
            )
    return result


def _query_embed_abi_tag(python_exe):
    """Return the CPython ABI tag of python-embed, e.g. 'cp312'."""
    result = subprocess.run(
        [python_exe, "-c",
         "import sys; print(f'cp{sys.version_info.major}{sys.version_info.minor}')"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _scan_pyd_abis(pkg_dir):
    """Walk pkg_dir and classify every *.pyd by its ABI tag.

    Returns (by_tag, untagged) where by_tag maps 'cp312' -> [paths...] and
    untagged is the list of .pyd files without a recognizable ABI suffix.
    """
    import re
    tag_re = re.compile(r'\.(cp\d+)-win_amd64\.pyd$')
    by_tag = {}
    untagged = []
    for root, _dirs, files in os.walk(pkg_dir):
        for fname in files:
            if not fname.endswith('.pyd'):
                continue
            path = os.path.join(root, fname)
            m = tag_re.search(fname)
            if m:
                by_tag.setdefault(m.group(1), []).append(path)
            else:
                untagged.append(path)
    return by_tag, untagged


def _find_matching_host_python(target_tag):
    """Locate a FULL CPython install (with include/ and libs/) matching target_tag.

    python-embed is a minimal runtime — it ships WITHOUT Python.h and
    python3XX.lib, so it cannot compile C extensions.  To rebuild HevolveAI's
    Cython extensions we need a full host Python install at the same
    version as python-embed (so the resulting .pyd ABI tag matches).

    Search order:
      1. `sys.executable` if its version matches target_tag.
      2. Python Launcher (`py -<major.minor>`), the default Windows
         installation flow.

    Returns absolute path to python.exe, or None.  None triggers an
    abort with clear instructions — automatic rebuild is not possible
    without a matching full Python install.
    """
    import re
    m = re.match(r'cp(\d)(\d+)$', target_tag)
    if not m:
        return None
    major, minor = int(m.group(1)), int(m.group(2))

    def _has_build_headers(pyexe):
        # A full CPython install puts Python.h at <prefix>/include/Python.h
        # and python3XX.lib at <prefix>/libs/python3XX.lib.  python-embed
        # skips both, which is how we distinguish embed from full install.
        base = os.path.dirname(pyexe)
        return (os.path.isfile(os.path.join(base, "include", "Python.h")) and
                os.path.isdir(os.path.join(base, "libs")))

    # 1. Self, if version matches.
    if sys.version_info.major == major and sys.version_info.minor == minor:
        if _has_build_headers(sys.executable):
            return sys.executable

    # 2. Windows `py` launcher — resolves e.g. `py -3.12` to the registered
    # Python 3.12 install, which is a full install (include/ + libs/) by
    # default.  Stdin must be closed to prevent py.exe from blocking on
    # interactive prompts (it can prompt if no matching version exists).
    try:
        r = subprocess.run(
            ["py", f"-{major}.{minor}", "-c",
             "import sys; print(sys.executable)"],
            capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
        )
        if r.returncode == 0:
            candidate = r.stdout.strip()
            if candidate and os.path.isfile(candidate) and _has_build_headers(candidate):
                return candidate
    except (OSError, subprocess.TimeoutExpired, FileNotFoundError):
        pass

    return None


def _hevolveai_pyd_freshness(hevolveai_src, target_tag):
    """(fresh, one line saying why) for the checkout's target-ABI .pyd.

    Fresh means every module HevolveAI's setup_cython.py compiles has a
    .<target_tag> .pyd, and setup_cython's own provenance record proves
    each .pyd was built from the .py now on disk.  Both the compile list
    (find_py_files) and the rule (compiled_provenance_problems, sha256 per
    source, one manifest per ABI) come from the checkout's setup_cython.py,
    the same file the rebuild below runs, so this keeps no second list and
    no second rule.  The missing-.pyd check is the one thing added here: in
    HevolveAI's tree a module with no .pyd still runs from source, but Nunba
    strips the .py after install (compile_hevolveai --strip-source), so it
    ships absent.

    Measured 2026-12-03: 149 cp312 .pyd built 2026-08-29 passed the
    ABI-only early-out, so every build shipped them, and
    learning/reality_discriminator.py (added 09-24) had no .pyd at all.

    A setup_cython.py that cannot be loaded, or lacks these functions,
    proves nothing, so the answer is not fresh.
    """
    import importlib.util
    suffix = f".{target_tag}-win_amd64.pyd"
    script = os.path.join(hevolveai_src, "setup_cython.py")
    try:
        spec = importlib.util.spec_from_file_location(
            "_hevolveai_setup_cython", script)
        setup_cython = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup_cython)
        py_files = sorted(setup_cython.find_py_files())
        unproven = setup_cython.compiled_provenance_problems(
            manifest_path=setup_cython.provenance_manifest_path(suffix),
            suffixes=(suffix,))
    except Exception as e:
        return False, (f"cannot prove the {suffix} files fresh: {script} "
                       f"({type(e).__name__}: {e})")
    missing = [p for p in py_files
               if not p.with_name(p.stem + suffix).is_file()]
    if not missing and not unproven:
        return True, (f"All {len(py_files)} compiled HevolveAI modules have a "
                      f"{suffix} built from the source on disk")
    first = (f"{missing[0].relative_to(setup_cython.SRC_ROOT).as_posix()} "
             f"has no {suffix}" if missing else unproven[0])
    return False, (f"HevolveAI .pyd stale: {len(missing)} of {len(py_files)} "
                   f"modules have no {suffix}, {len(unproven)} .pyd not proven "
                   f"built from the source on disk (first: {first})")


def _rebuild_hevolveai_cython(python_exe, hevolveai_src):
    """Rebuild HevolveAI's Cython extensions with python-embed's ABI.

    HevolveAI's MANIFEST.in copies .pyd files into the install as-is (no
    Cython recompile), so whatever ABI they were built under is the ABI
    that lands in python-embed.  If that doesn't match python-embed's
    Python version, every compiled submodule fails to load at runtime
    with `DLL load failed` (the missing DLL is the wrong-version
    python3XX.dll).  Rebuilding in-place here before `pip install`
    guarantees alignment.

    Build interpreter selection:
      - We CANNOT use python-embed itself — it lacks include/ + libs/
        needed for C extension compilation.
      - We locate a FULL CPython install at the same major.minor via
        _find_matching_host_python().  Its ABI tag matches python-embed.

    Build isolation:
      - A scratch venv at <hevolveai_src>/_build_venv_<tag>/ avoids
        polluting the host Python's site-packages with build-time deps
        (cython, setuptools, wheel).  The venv is removed on success.

    If MSVC Build Tools are absent the Cython compile step WILL fail.
    We surface a clear remediation message rather than let the build
    continue and emit a broken Nunba bundle.
    """
    target_tag = _query_embed_abi_tag(python_exe)
    if not target_tag:
        print("  WARN: could not query python-embed ABI tag; skipping rebuild")
        return

    pkg_dir = os.path.join(hevolveai_src, "src", "hevolveai")
    if not os.path.isdir(pkg_dir):
        print(f"  NOTE: {pkg_dir} not found — hevolveai may be pure-Python; skipping")
        return

    # Pre-scan: what ABIs are currently present?
    by_tag, _untagged = _scan_pyd_abis(pkg_dir)
    pre_counts = {tag: len(paths) for tag, paths in by_tag.items()}
    print(f"  Target ABI: .{target_tag}-win_amd64.pyd")
    print(f"  Current .pyd counts by ABI: {pre_counts or 'none'}")

    # Early-out: skip the expensive rebuild only when every .pyd matches the
    # target ABI with no stragglers AND is built from the source on disk.
    # This keeps reruns cheap.  Matching the ABI alone shipped the 08-29
    # HevolveAI in every build (see _hevolveai_pyd_freshness).
    if pre_counts.get(target_tag, 0) > 0 and len(pre_counts) == 1:
        fresh, why = _hevolveai_pyd_freshness(hevolveai_src, target_tag)
        print(f"  {why}; {'skipping rebuild' if fresh else 'rebuilding'}")
        if fresh:
            return
    else:
        print(f"  Not every .pyd is .{target_tag}; rebuilding")

    # Locate a build interpreter — needs full include/ + libs/.
    build_python = _find_matching_host_python(target_tag)
    if not build_python:
        py_ver = f"{target_tag[2]}.{target_tag[3:]}"  # cp312 -> 3.12
        print(f"  ERROR: no full CPython {py_ver} install found on host.")
        print("         A full install (with include/ + libs/) is required to")
        print("         rebuild HevolveAI's Cython extensions for the target ABI.")
        print("")
        print(f"  FIX: install Python {py_ver} from python.org (NOT the embeddable")
        print("       zip — that one lacks headers), then re-run this script.")
        print(f"       Or make sure `py -{py_ver}` resolves to your Python {py_ver}.")
        sys.exit(1)
    print(f"  Build interpreter: {build_python}")

    # Delete stale .pyd files from the source tree that DON'T match target ABI.
    # Without this, `pip install` would copy them anyway (MANIFEST grabs
    # everything that ends in .pyd), bloating python-embed with dead weight
    # AND making it harder to spot if the rebuild silently did nothing.
    removed = 0
    for tag, paths in by_tag.items():
        if tag == target_tag:
            continue
        for path in paths:
            try:
                os.remove(path)
                removed += 1
            except OSError as e:
                print(f"  WARN: could not delete stale {os.path.basename(path)}: {e}")
    if removed:
        print(f"  Removed {removed} stale .pyd files with non-{target_tag} ABI")

    # Scratch venv for build-time deps.  Isolates cython/setuptools/wheel
    # from the host Python's site-packages.  Named after the ABI tag so
    # concurrent builds for different targets don't clobber each other.
    venv_dir = os.path.join(hevolveai_src, f"_build_venv_{target_tag}")
    if os.path.isdir(venv_dir):
        print(f"  Reusing existing build venv: {venv_dir}")
    else:
        print(f"  Creating build venv: {venv_dir}")
        venv_result = run(
            [build_python, "-m", "venv", venv_dir],
            check=False, capture_output=True, text=True, timeout=120,
        )
        if venv_result.returncode != 0:
            print("  ERROR: venv creation failed.")
            print(f"  stderr: {(venv_result.stderr or '')[:400]}")
            sys.exit(1)

    venv_python = os.path.join(venv_dir, "Scripts", "python.exe")
    if not os.path.isfile(venv_python):
        print(f"  ERROR: venv python not at expected path: {venv_python}")
        sys.exit(1)

    # Install build-time deps into the venv.
    print("  Installing Cython/setuptools/wheel into build venv...")
    cy_install = run(
        [venv_python, "-m", "pip", "install",
         "cython", "setuptools", "wheel",
         "--no-warn-script-location"],
        check=False, capture_output=True, text=True, timeout=180,
    )
    if cy_install.returncode != 0:
        print("  ERROR: Cython install failed; rebuild cannot proceed.")
        print(f"  pip stderr: {(cy_install.stderr or '')[:400]}")
        sys.exit(1)

    # Run the rebuild.  Long timeout — setup_cython.py compiles ~150 files;
    # MSVC cl.exe is slow on Windows.  30 minutes is generous but bounded.
    # The venv python matches python-embed's major.minor, so the .pyd tags
    # produced here will match python-embed's ABI.
    print(f"  Rebuilding Cython extensions in {pkg_dir} ...")
    build_result = run(
        [venv_python, "setup_cython.py"],
        check=False, cwd=hevolveai_src,
        timeout=1800,
    )
    if build_result.returncode != 0:
        print("  ERROR: HevolveAI Cython rebuild FAILED.")
        print("  Most likely cause: MSVC Build Tools missing.")
        print("  Fix: install 'Desktop development with C++' from:")
        print("       https://visualstudio.microsoft.com/visual-cpp-build-tools/")
        print("  Then re-run this script.")
        sys.exit(1)

    # Post-scan: verify new .pyd landed for target ABI.
    by_tag_post, _ = _scan_pyd_abis(pkg_dir)
    post_match = len(by_tag_post.get(target_tag, []))
    if post_match == 0:
        print(f"  ERROR: rebuild produced zero .{target_tag}-win_amd64.pyd files.")
        print("  Something is wrong with setup_cython.py — check its output above.")
        sys.exit(1)
    print(f"  Rebuild OK: {post_match} .{target_tag}-win_amd64.pyd files present")

    # Spot-check a critical submodule that frame_store.py relies on.
    canary = os.path.join(pkg_dir, "embodied_ai", "utils",
                          f"visual_encoding.{target_tag}-win_amd64.pyd")
    if not os.path.isfile(canary):
        print(f"  WARN: canary {os.path.basename(canary)} missing after rebuild.")
        print("  frame_store.try_import_hevolveai_names() will fall back to numpy.")
    else:
        print(f"  Canary present: {os.path.relpath(canary, hevolveai_src)}")


def _print_failure_postscript():
    """Diagnostic block printed whenever the rebuild aborts.

    The cardinal rule of the forward-only design: if anything fails,
    the live ``python-embed/`` is unchanged and the scratch tree is
    left intact for forensics.  A subsequent re-run will wipe the
    scratch dir at step 1 and start fresh.
    """
    print()
    print("  Rebuild ABORTED — atomic swap NOT performed.")
    if os.path.isdir(EMBED_DIR_FINAL):
        print(f"  Live tree (untouched):   {EMBED_DIR_FINAL}")
    else:
        print(f"  Live tree:               {EMBED_DIR_FINAL} (does not exist)")
    if os.path.isdir(EMBED_DIR):
        try:
            sz = sum(
                os.path.getsize(os.path.join(r, f))
                for r, _, files in os.walk(EMBED_DIR)
                for f in files
            ) / 1e6
            print(f"  Scratch tree (forensic): {EMBED_DIR} ({sz:.0f} MB)")
        except OSError:
            print(f"  Scratch tree (forensic): {EMBED_DIR}")
    print()
    print("  Re-run after fixing the underlying error.  The next run")
    print("  will wipe the scratch dir at step 1 and start fresh.")


def _do_overlay_only():
    """Apply the venv + ensurepip + launcher overlay to the live tree.

    Useful when EMBED_DEPS is unchanged (so a full rebuild would be
    wasteful) but the existing ``python-embed/`` predates the overlay.
    Modifies the live tree in place — the overlay only adds files
    (Lib/venv/, Lib/ensurepip/, the two launcher .exe binaries), so a
    crash mid-overlay leaves the tree usable for everything else; the
    next run can simply re-apply.
    """
    if not os.path.isdir(EMBED_DIR_FINAL):
        print(f"  ERROR: {EMBED_DIR_FINAL} does not exist.")
        print( "         --overlay-only patches an existing python-embed in place.")
        print( "         Run without --overlay-only to do a full rebuild.")
        sys.exit(1)
    # _overlay_venv_and_ensurepip() writes into module-level EMBED_DIR.
    # In overlay-only mode we want it to write into the LIVE tree, so
    # rebind EMBED_DIR for the duration of this call.
    global EMBED_DIR
    saved = EMBED_DIR
    EMBED_DIR = EMBED_DIR_FINAL
    try:
        step(f"Overlay-only: applying venv + ensurepip + launcher onto {EMBED_DIR_FINAL}")
        _overlay_venv_and_ensurepip()
    finally:
        EMBED_DIR = saved
    print()
    print("  Overlay applied successfully.")


def _atomic_swap():
    """Replace EMBED_DIR_FINAL with the freshly built scratch tree.

    Reached only after step 8 verification has succeeded.  Sequence:
      1. Move existing live tree -> ``<live>.discard-<timestamp>``
      2. Move scratch tree -> live location
      3. Best-effort rmtree of the discarded prior tree

    Step 1 is atomic on Windows when both source and target are on the
    same volume (which they always are — sibling dirs in PROJECT_DIR).
    Step 2 is similarly atomic.  If step 3 fails (file held open by
    another process, antivirus lock, etc.) the build is still complete
    and correct — leftover dir is safe to rm manually later.
    """
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    discard_dir = f"{EMBED_DIR_FINAL}.discard-{timestamp}"
    if os.path.isdir(EMBED_DIR_FINAL):
        print(f"  Moving live tree aside: {EMBED_DIR_FINAL} -> {os.path.basename(discard_dir)}")
        os.rename(EMBED_DIR_FINAL, discard_dir)
    print(f"  Promoting scratch:      {os.path.basename(EMBED_DIR)} -> {os.path.basename(EMBED_DIR_FINAL)}")
    os.rename(EMBED_DIR, EMBED_DIR_FINAL)
    if os.path.isdir(discard_dir):
        try:
            shutil.rmtree(discard_dir)
            print(f"  Removed prior tree:     {os.path.basename(discard_dir)}")
        except OSError as _e:
            print(f"  WARN: could not remove {discard_dir}: {_e}")
            print( "        Build is complete and correct; safe to delete manually.")


def main():
    parser = argparse.ArgumentParser(
        description="Rebuild python-embed for cx_Freeze runtime parity"
    )
    parser.add_argument(
        "--overlay-only",
        action="store_true",
        help=(
            "Apply only the venv + ensurepip + launcher overlay to the "
            "EXISTING python-embed/ in place.  Skips download + pip install "
            "+ verification.  Use when deps are unchanged but the overlay "
            "is missing from a prior snapshot."
        ),
    )
    args = parser.parse_args()

    if args.overlay_only:
        _do_overlay_only()
        return

    # Forward-only atomic rebuild: every step writes to the scratch dir.
    # Live python-embed/ is untouched until _atomic_swap() at the end,
    # which only runs if every install + verify succeeds.
    try:
        _run_rebuild_steps()
    except SystemExit:
        # A step called sys.exit(N) explicitly (e.g. canary failure).
        # Diagnostic was already printed; just emit the standard
        # postscript so the user sees the scratch path + next steps.
        _print_failure_postscript()
        raise
    except BaseException as e:
        # subprocess.CalledProcessError, network failure, disk full,
        # KeyboardInterrupt, anything else.  The live tree is safe.
        print()
        print(f"  FATAL: {type(e).__name__}: {e}")
        _print_failure_postscript()
        sys.exit(1)


def _run_rebuild_steps():
    """Execute steps 1-9 of the atomic rebuild.

    Every step writes into ``EMBED_DIR`` (the scratch tree).  Step 9
    is the atomic swap into ``EMBED_DIR_FINAL``.  Any uncaught
    exception leaves the scratch tree in place and the live tree
    untouched.
    """
    # Deps come from deps.py; fall back to requirements file if it exists
    embed_deps = get_embed_install_list(include_torch=False)
    print(f"  deps.py: {len(embed_deps)} embed deps + torch (separate)")
    if os.path.isfile(REQUIREMENTS_FILE):
        print(f"  NOTE: {REQUIREMENTS_FILE} exists but deps.py is authoritative")

    # 1. Prepare the scratch dir.  Forward-only design: we never touch
    # EMBED_DIR_FINAL until step 9's atomic swap, which only runs after
    # every install + every verification has passed.
    step("1. Preparing scratch dir for atomic build")
    if os.path.isdir(EMBED_DIR):
        print(f"  Removing leftover scratch dir: {EMBED_DIR}")
        shutil.rmtree(EMBED_DIR)
    print(f"  Scratch dir:        {EMBED_DIR}")
    print(f"  Live (swap target): {EMBED_DIR_FINAL} (untouched until step 9)")

    # 2. Download Python 3.12 embeddable zip
    step(f"2. Downloading Python {PY_VERSION} embeddable zip")
    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = os.path.join(tmpdir, "python-embed.zip")
        print(f"  URL: {PY_EMBED_URL}")
        urllib.request.urlretrieve(PY_EMBED_URL, zip_path)
        print(f"  Downloaded: {os.path.getsize(zip_path) / 1e6:.1f} MB")

        # 3. Extract into the scratch dir
        step("3. Extracting to python-embed.building/")
        os.makedirs(EMBED_DIR, exist_ok=True)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(EMBED_DIR)  # noqa: S202 — source is python.org embed zip verified by URL pin
        print(f"  Extracted {len(os.listdir(EMBED_DIR))} files")

    # 4. Enable pip: edit ._pth file to enable site packages.
    #
    # MUST run BEFORE step 3b's overlay verification.  The default
    # embeddable ._pth ships with only ``python312.zip`` and ``.`` on
    # sys.path — it does NOT include ``Lib``.  Without ``Lib`` in the
    # path the freshly overlaid ``Lib/venv/`` is unreachable and
    # ``python -m venv --help`` fails with ``No module named venv``,
    # which aborts the rebuild at step 3b.  We therefore configure
    # ._pth first so that step 3b's verification gates can actually
    # find the overlay it just dropped on disk.
    step("4. Configuring ._pth for site packages")
    pth_files = [f for f in os.listdir(EMBED_DIR) if f.endswith("._pth")]
    if pth_files:
        pth_path = os.path.join(EMBED_DIR, pth_files[0])
        with open(pth_path) as f:
            content = f.read()
        # Uncomment "import site" and add Lib path
        content = content.replace("#import site", "import site")
        if "import site" not in content:
            content += "\nimport site\n"
        # Add Lib to path
        if "Lib" not in content:
            content = "Lib\n" + content
        with open(pth_path, "w") as f:
            f.write(content)
        print(f"  Updated {pth_files[0]}")

    # Create Lib/site-packages directory
    sp_dir = os.path.join(EMBED_DIR, "Lib", "site-packages")
    os.makedirs(sp_dir, exist_ok=True)

    # 3b. Restore venv + ensurepip from the regular Python source.
    # The embeddable distribution strips both, which breaks every
    # runtime `python -m venv` call (TTS backend isolation, etc.).
    # See _overlay_venv_and_ensurepip() docstring for full rationale.
    # Runs AFTER step 4 so the overlay's own verification (`python
    # -m venv --help`) can see Lib on sys.path.
    step("3b. Overlaying venv + ensurepip from CPython source")
    _overlay_venv_and_ensurepip()

    # 5. Install pip
    step("5. Installing pip via get-pip.py")
    getpip_path = os.path.join(EMBED_DIR, "get-pip.py")
    urllib.request.urlretrieve(PY_GETPIP_URL, getpip_path)
    python_exe = os.path.join(EMBED_DIR, "python.exe")
    run([python_exe, getpip_path, "--no-warn-script-location"])
    os.remove(getpip_path)

    # Verify pip
    result = run([python_exe, "-m", "pip", "--version"], capture_output=True, text=True)
    if result.returncode == 0:
        print(f"  pip installed: {result.stdout.strip()}")
    else:
        print("  ERROR: pip installation failed!")
        sys.exit(1)

    # 6. Install packages from deps.py (centralized dependency management)
    step("6. Installing packages from deps.py (this may take a while)")
    # Install setuptools + wheel first (needed to build source dists)
    print("  Installing setuptools + wheel...")
    run([python_exe, "-m", "pip", "install",
         "setuptools", "wheel",
         "--no-warn-script-location"], timeout=120)

    # Install torch first (needs special --index-url for CUDA variant).
    # 1800 s, like the Cython rebuild in 7a-prebuild: torch is by far the
    # biggest install here.  Measured 2026-09-14: torch 2.10.0+cpu (a
    # 113.7 MB wheel, downloaded in 5 s) was still installing at 600 s --
    # thousands of files, each walked by the OS scanner, on a loaded box --
    # and the timeout aborted the whole rebuild.
    torch_spec = get_torch_spec()
    torchaudio_ver = EMBED_DEPS.get("torchaudio")
    torchaudio_spec = f"torchaudio=={torchaudio_ver}" if torchaudio_ver else "torchaudio"
    print(f"  Installing {torch_spec} + {torchaudio_spec} from {TORCH_INDEX_URL}...")
    run([python_exe, "-m", "pip", "install",
         torch_spec, torchaudio_spec,
         "--index-url", TORCH_INDEX_URL,
         "--no-warn-script-location"], timeout=1800)

    # Install remaining embed deps from deps.py
    print(f"  Installing {len(embed_deps)} embed dependencies...")
    run([python_exe, "-m", "pip", "install"] + embed_deps +
        ["--no-warn-script-location",
         "--no-deps"],  # no-deps to avoid pulling unexpected versions
        timeout=600)

    # Resolve any missing transitive deps
    print("  Resolving transitive dependencies...")
    run([python_exe, "-m", "pip", "install"] + embed_deps +
        ["--no-warn-script-location"],
        timeout=600)

    # 7. Install HevolveAI (Continual Learner) — MUST come before hart-backend
    #    The distribution is `hevolveai` (the old `embodied-ai` name is
    #    gone); installing from the local sibling avoids the private git fetch.
    hevolveai_src = HEVOLVEAI_SRC if os.path.isdir(HEVOLVEAI_SRC) else None

    # 7a-prebuild: Align HevolveAI .pyd ABI with python-embed.
    #
    # HevolveAI ships as Cython-compiled binaries.  Its MANIFEST.in is:
    #     recursive-exclude src *.py
    #     recursive-include src *.pyd
    # so `pip install <hevolveai_src>` copies the pre-built .pyd files AS-IS
    # and does NOT rebuild them.  If those .pyd were built under Python 3.11
    # (e.g. someone ran build_hevolveai.bat with conda's 3.11 on PATH), they
    # arrive in python-embed tagged `.cp311-win_amd64.pyd` — and the bundled
    # Python 3.12 silently refuses to load them.  Failure mode at Nunba
    # runtime: `ImportError: DLL load failed while importing visual_encoding`
    # (python311.dll is not bundled).  The frame_store.py fallback to numpy
    # makes the damage invisible: HevolveAI's visual encoder is just gone.
    #
    # Fix: ALWAYS rebuild the Cython extensions using python-embed's own
    # python.exe right before install.  Tag is guaranteed to match.
    if hevolveai_src:
        step("7a-prebuild. Rebuilding HevolveAI Cython extensions with target ABI")
        _rebuild_hevolveai_cython(python_exe, hevolveai_src)

    step("7a. Installing HevolveAI (Embodied Continual Learner With Hiveintelligence)")
    _hevolveai_installed = False
    if hevolveai_src:
        # 600s, matching the other heavy installs above.  This builds a
        # wheel FROM A SOURCE TREE, the slowest install shape here, and it
        # runs right after ~1.5 GB of package writes with the OS scanner
        # walking every new file.  Measured 2026-08-20: hart-backend (7b,
        # same shape) took 84s idle but blew past 120s in that context and
        # hard-aborted the build.  A timeout here ships nothing.
        run([python_exe, "-m", "pip", "install", hevolveai_src,
             "--no-warn-script-location", "--no-deps"], timeout=600)
        print(f"  Installed from {hevolveai_src}")
        _hevolveai_installed = True
    else:
        print(f"  WARNING: HevolveAI not found at {HEVOLVEAI_SRC}, skipping")

    # 7b. Install hart-backend (non-editable for cx_Freeze compatibility)
    step("7b. Installing hart-backend")
    # The sibling HARTOS, not a stale fallback clone -- see _hart_backend_source.
    hevolve_src = _hart_backend_source()

    _hart_backend_installed = False
    if hevolve_src:
        # 600s -- see 7a.  This is the step that actually blew the 120s cap
        # on 2026-08-20 ("Building wheel for hart-backend ... still
        # running..." -> TimeoutExpired -> atomic swap NOT performed).
        # HARTOS builds an 8.74 MB wheel against hevolveai's 1.15 MB, which
        # is the only reason 7a survived the same cap and 7b did not.
        run([python_exe, "-m", "pip", "install", hevolve_src,
             "--no-warn-script-location", "--no-deps"], timeout=600)
        print(f"  Installed from {hevolve_src}")
        _hart_backend_installed = True
    else:
        print("  WARNING: hart-backend source not found, skipping")

    # 7c. Write sitecustomize.py — injects ~/.nunba/site-packages at the
    # FRONT of sys.path for every python-embed subprocess. Without this,
    # gpu_worker subprocesses spawned by the frozen Nunba app can't see
    # the real CUDA torch that install_gpu_torch() drops into
    # ~/.nunba/site-packages — they get the 0.0.0 stub instead, and every
    # transformers-based TTS/VLM worker crashes with torch.types missing.
    # PYTHONPATH doesn't help because python-embed's _pth file disables it.
    step("7c. Writing sitecustomize.py (~/.nunba/site-packages injector)")
    sitecustomize_path = write_sitecustomize(sp_dir)
    print(f"  Wrote: {sitecustomize_path}")

    # 8. Verification — HARD GATE for the atomic swap.
    #
    # All checks below run with check=False so we can collect every
    # failure into _failures rather than aborting on the first one
    # (more diagnostic value).  At the end of step 8 we inspect the
    # list: if anything critical failed, sys.exit(1) — which the outer
    # main() catches and turns into a clean abort with the postscript.
    # The atomic swap (_atomic_swap()) is only reached when this list
    # is empty.
    step("8. Verification (hard gate — atomic swap only on full pass)")
    _failures = []

    def _verify(label, cmd, critical=True, _capture=True):
        r = run(cmd, check=False, capture_output=True, text=True)
        if r.returncode == 0:
            print(f"  PASS: {label}: {(r.stdout or '').strip() or 'ok'}")
            return True
        err_head = (r.stderr or r.stdout or '').strip()[:400]
        if critical:
            print(f"  FAIL: {label}: {err_head}")
            _failures.append((label, err_head))
        else:
            print(f"  WARN (non-critical): {label}: {err_head}")
        return False

    _verify("torch import",
            [python_exe, "-c",
             "import torch; print(f'torch {torch.__version__} CUDA={torch.cuda.is_available()}')"])
    _verify("torch._C load",
            [python_exe, "-c", "import torch._C; print('torch._C OK')"])
    _verify("transformers import",
            [python_exe, "-c",
             "import transformers; print(f'transformers {transformers.__version__}')"])

    # HevolveAI (Continual Learner) Cython submodules.
    #
    # We specifically import SUBMODULES backed by Cython .pyd files
    # (visual_encoding, etc.), not just the top-level `hevolveai`
    # package.  The package is mostly an __init__.pyd which can load
    # even when the rest of the ABI is wrong — that's the exact trap
    # we fell into before (top-level import succeeded but every
    # submodule failed with `DLL load failed while importing
    # visual_encoding` at Nunba runtime).  If any canary fails the
    # bundle is unusable, so they're critical — UNLESS the install
    # itself was skipped at step 7a because hevolveai source wasn't
    # available (fork PR / dev env without HEVOLVE_REPO_TOKEN).  In
    # that case we degrade canary failures to WARN, matching the
    # fork-friendly gate at .github/workflows/build.yml:86-117 that
    # explicitly allows missing siblings.  hart-backend below now uses
    # this same flag-driven pattern (it previously hardcoded
    # critical=False, which is why its dead canary went unnoticed).
    # This is the single source
    # of truth for "was hevolveai actually installed" — both step 7a
    # and the canary read the same `_hevolveai_installed` flag, so
    # the install-skip / canary-skip can never drift apart.
    canaries = [
        "hevolveai",
        "hevolveai.embodied_ai.utils.visual_encoding",
        "hevolveai.embodied_ai.learning.temporal_coherence",
        "hevolveai.embodied_ai.memory.episodic_memory",
    ]
    for mod in canaries:
        _verify(f"hevolveai canary: {mod}",
                [python_exe, "-c", f"import {mod}; print('{mod} OK')"],
                critical=_hevolveai_installed)

    # hart-backend canary.  Critical ONLY when 7b actually installed it —
    # same flag-driven pattern as the hevolveai canaries above, so an
    # install-skip and a canary-skip can never drift apart.  A dev tree
    # without the sibling checked out still swaps; a tree WITH it now has
    # to prove the biggest dependency imports.
    #
    # The module is `core`, not `hartos_backend`.  `hartos_backend` is not
    # and never was a module — it is the SOURCE DIRECTORY name
    # (HARTOS_BACKEND_SRC = .../hartos_backend_src, :76).  The distribution
    # is `hart-backend` and its top_level.txt ships core, agent_identity,
    # agent_ledger, create_recipe, hart_intelligence, ... — no
    # `hartos_backend` anywhere.  So this check raised ModuleNotFoundError
    # on EVERY build, was demoted to a WARN, and therefore verified nothing:
    # the hard gate covered torch, torch._C, transformers and four hevolveai
    # modules while the largest and most import-fragile dependency went
    # unchecked.  Observed 2026-08-19 on a full scratch rebuild.
    #
    # `core` and not `hart_intelligence`: importing hart_intelligence pulls
    # `from hart_intelligence_entry import *`, which starts VisionService and
    # binds a WebSocket port — side effects a build-time canary must not
    # have.  `core` is the canonical HARTOS package (CLAUDE.md), imports
    # clean and fast, and doubles as a check that Nunba has not grown its
    # own colliding `core/`.
    #
    # `core` alone passed an April install too: it existed before
    # 2026-08-30. HART_BACKEND_CANARY also requires the `hartos` package and
    # NO top-level create_recipe, so a stale flat-layout install fails here
    # and is never swapped in.
    _verify("hart-backend import",
            [python_exe, "-c", HART_BACKEND_CANARY],
            critical=_hart_backend_installed)

    # LiveKit, for voice with your agent in a call (deps.py EMBED_DEPS says
    # why it is here).  rtc loads its native FFI library only when its first
    # client is made (livekit/rtc/_ffi_client.py, FfiClient.__init__), so
    # the import alone would pass with an unloadable library: load it.
    # livekit 1.1.10 is pinned, so the private module path is stable.
    # This proves python-embed's own install, so a broken one is never
    # swapped in.  It does NOT prove a call works: HARTOS runs in Nunba.exe,
    # where lib/ shadows python-embed's protobuf and the rest, and this
    # passed on a bundle where Nunba.exe could not import livekit.  The gate
    # for that is app.py --validate (Phase 2b), run inside the frozen exe.
    _verify("livekit import + FFI library load",
            [python_exe, "-c",
             "from livekit import api, rtc; "
             "from livekit.rtc._ffi_client import get_ffi_lib; get_ffi_lib(); "
             "print('livekit api + rtc OK')"])

    # Informational — package count + python version
    pkg_list = run([python_exe, "-m", "pip", "list", "--format=columns"],
                   check=False, capture_output=True, text=True)
    if pkg_list.returncode == 0:
        pkg_count = len((pkg_list.stdout or '').strip().split("\n")) - 2
        print(f"  Total packages installed: {pkg_count}")
    pyver = run([python_exe, "--version"], check=False,
                capture_output=True, text=True)
    if pyver.returncode == 0:
        print(f"  Python: {(pyver.stdout or '').strip()}")

    if _failures:
        print()
        print(f"  {len(_failures)} critical verification(s) FAILED:")
        for label, err in _failures:
            print(f"    - {label}")
            for ln in err.splitlines()[:4]:
                print(f"        {ln}")
        print()
        if any(label.startswith('hevolveai') for label, _ in _failures):
            print("  HevolveAI submodule failure means Nunba's visual encoder")
            print("  would silently fall back to numpy at runtime.  Refusing")
            print("  to ship.")
            print("  Look for .cp*-win_amd64.pyd files in")
            print(f"  {EMBED_DIR}/Lib/site-packages/hevolveai/")
            print("  whose ABI tag != cp312.")
        else:
            print("  Refusing to ship a python-embed whose dependencies do")
            print("  not import (see the failures above).")
        sys.exit(1)

    # 9. Atomic swap — verification passed, promote scratch to live.
    # This is the ONLY moment EMBED_DIR_FINAL is touched in the entire
    # rebuild.  After the swap the scratch dir no longer exists.
    step("9. Atomic swap: python-embed.building -> python-embed")
    _atomic_swap()

    step("DONE")
    print("  python-embed rebuilt with Python 3.12 and atomic-swapped into place")
    print("  Next: rebuild the frozen exe with setup_freeze_nunba.py")


if __name__ == "__main__":
    main()
