"""
tts/backend_venv.py - Per-backend virtual environment infrastructure.

Track A of the TTS-venv-isolation refactor (Phase 6). Motivation:

  The main Nunba interpreter runs transformers 5.1.0 (chatterbox_ml,
  f5, etc.). parler-tts==0.2.2 needs transformers<4.47. The two pins
  are mutually exclusive — there is no "middle-ground" dependency set.

  Solution: each backend that imposes its own transitive-dep cage
  gets its OWN venv under ~/Documents/Nunba/data/venvs/<backend>/.
  The main interpreter stays pristine; the backend's worker runs
  inside its venv via subprocess.

  tts/_torch_probe.py + integrations/service_tools/gpu_worker.py
  already run backends in subprocess. This module is the venv-aware
  layer that sits under them: the subprocess python exe is the venv's,
  not the frozen app's python-embed.

Public API
----------
  venv_root()                                 -> Path
  venv_path(backend)                          -> Path
  ensure_venv(backend, python_version="3.11") -> Path         (python exe)
  install_into_venv(backend, packages)        -> (ok, msg)
  install_in_background(backend, packages)    -> 'started' | 'running'
  background_install(backend)                 -> dict | None
  invoke_in_venv(backend, module, args, timeout=120)
                                               -> (rc, stdout, stderr)
  is_venv_healthy(backend)                    -> bool
  wipe_venv(backend)                          -> None

Design notes
------------
  * Idempotent: ensure_venv short-circuits if the python exe already
    exists and the venv was built by this app's venv interpreter
    (core.venv_paths.venv_mismatch). A venv another interpreter built is
    rebuilt by the installed app and refused by a source run.
    Re-entrant-safe.
  * Survives reinstall: venvs live in the user-writable
    ~/Documents/Nunba/data/venvs/ tree (via
    core.platform_paths.get_data_dir), NOT under Program Files, so a
    Nunba uninstall/reinstall leaves them intact.
  * DRY with tts/package_installer.py: version-spec stripping goes
    through `_canonical_import_name`. The lock-file plumbing reuses
    `_acquire_file_lock` / `_release_file_lock`. Logs share the one log
    folder, core.platform_paths.get_log_dir().
  * Cross-OS: uses `sys.executable -m venv`, resolves python via
    pathlib (Scripts/python.exe on Windows, bin/python on POSIX).
  * Override hook: NUNBA_VENV_ROOT_OVERRIDE env var lets tests drop
    the venv root into tmp_path.
  * Not only voices: any optional dependency whose pins conflict with
    python-embed's gets its venv here.  HARTOS's trending-songs worker
    (integrations/trends/daily_job.py, venv 'ig_trends', instagrapi) is
    installed through install_in_background on the owner's yes, because
    its caller is the agent daemon's tick, which never blocks.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

logger = logging.getLogger("NunbaBackendVenv")


def _kill_proc_tree(proc: subprocess.Popen) -> None:
    """Kill a subprocess AND all of its descendants.

    pip can spawn grandchildren (wheel builds, vendored downloaders) that
    inherit the stdout/stderr pipes.  Killing only the direct child leaves
    those pipes open, so the reader threads never see EOF and
    ``communicate()`` hangs forever *despite* a timeout — the exact deadlock
    py-spy caught wedging auto-setup on a TTS backend install.  Reap the whole
    tree instead.
    """
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            si_k = cf_k = None
            try:
                from tts._subprocess import hidden_startupinfo
                si_k, cf_k = hidden_startupinfo()
            except Exception:
                si_k = cf_k = None
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=30,
                startupinfo=si_k, creationflags=cf_k or 0,
            )
        else:
            import signal as _signal
            try:
                os.killpg(os.getpgid(proc.pid), _signal.SIGKILL)
            except Exception:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass

# Import-validate timeout for `python -c "import <pkg>"` probes.  Default
# is 90s (was 30s — too short for backends that initialize CUDA on import,
# notably chatterbox_turbo which observed a hard rc=124 timeout in
# venv_chatterbox_turbo.log on 2026-05-04).  Env-overridable so a future
# even-heavier backend can bump this without a code change.  Lower bound
# is 30s — anything below that is wishful thinking on a cold-cache start.
_IMPORT_PROBE_TIMEOUT = max(
    30, int(os.environ.get("NUNBA_TTS_IMPORT_PROBE_TIMEOUT", "90"))
)

# ── Venv root resolution ─────────────────────────────────────────────

def _reset_cache_for_tests() -> None:
    """Reset the cached venv root.  Test hook only.

    Delegates to ``core.venv_paths.reset_venv_root_cache`` since the
    actual cache moved there as part of the parallel-path elimination
    (2026-05-03).  9 journey tests (J215–J219) call this to clear state
    between cases that mutate ``NUNBA_VENV_ROOT_OVERRIDE`` — the
    forwarding here keeps them green without rewriting every call site.
    """
    try:
        from core.venv_paths import reset_venv_root_cache as _reset
    except ImportError:
        # HARTOS before 09c1df788 (an install may carry one): the same
        # function under its old name, which HARTOS keeps as an alias.
        from core.venv_paths import _reset_cache_for_tests as _reset
    _reset()


def venv_root() -> Path:
    """Return the root directory that holds every backend venv.

    Single source of truth lives in ``core.venv_paths.venv_root()`` so
    this install path and HARTOS's ``gpu_worker._resolve_backend_venv_python``
    spawn path can never disagree.  Returned as ``Path`` (not str) for
    backward compat with the rest of this module.
    """
    from core.venv_paths import venv_root as _canonical_venv_root
    return Path(_canonical_venv_root())


def venv_path(backend: str) -> Path:
    """Return the directory for a specific backend's venv."""
    from core.venv_paths import venv_path as _canonical_venv_path
    return Path(_canonical_venv_path(backend))


def _validate_backend_name(backend: str) -> None:
    """Reject unsafe backend names before they touch the filesystem.

    Thin shim — single source of truth lives in ``core.venv_paths``.
    Kept module-local because 5 callers in this file already use the
    bare name and the public API in PHASE6_RESULTS.md documents it
    here.
    """
    try:
        from core.venv_paths import validate_backend_name as _validate
    except ImportError:
        # HARTOS before 09c1df788: the old name, kept by HARTOS as an alias.
        from core.venv_paths import _validate_backend_name as _validate
    _validate(backend)


# ── Venv python exe resolution ───────────────────────────────────────


def _python_exe_in(vpath: Path) -> Path:
    """Return the Python executable inside a venv directory."""
    if sys.platform == "win32":
        return vpath / "Scripts" / "python.exe"
    return vpath / "bin" / "python"


# ── ensure_venv ──────────────────────────────────────────────────────


def _resolve_venv_creator_python() -> str:
    """Return the path to the python interpreter that should drive
    ``python -m venv``.

    In a cx_Freeze bundled install, ``sys.executable`` is the **app
    binary** (``Nunba.exe``) — not a real Python interpreter.  Spawning
    ``Nunba.exe -m venv <path>`` boots Nunba's main entry, which sees
    the running Nunba on :5000, exits as a duplicate-instance, and
    leaves the venv directory empty.  Symptom (logged 2026-05-01):

        venv module output: 'Nunba is already running on port 5000.
        Exiting duplicate instance.'
        venv created but python exe missing at .../Scripts/python.exe

    Resolution:
      1. Frozen mode — look for ``python-embed/python.exe`` next to
         the app binary.  python.org's embeddable distribution strips
         ``Lib/venv/`` and ``Lib/ensurepip/``, which made bare
         ``python-embed/python.exe -m venv`` crash with
         ``No module named venv.__main__`` (logged 2026-05-02).  The
         build pipeline now overlays both packages from the matching
         CPython source tarball — see
         ``scripts/rebuild_python_embed.py:_overlay_venv_and_ensurepip``.
         Bundles produced after that change have a working ``venv``
         module under ``python-embed/Lib/venv/``.
      2. Dev mode — ``sys.executable`` is a real Python, use it.

    The bundled interpreter is the same Python version Nunba was
    built against, so the venv it creates is binary-compatible with
    everything Nunba already imported.

    The answer is ``core.venv_paths.venv_creator_python`` (the same one
    the spawn path judges a venv against, so a venv this creates is one
    the worker will run); this wrapper only refuses loudly when a frozen
    build has no bundled interpreter.
    """
    from core.venv_paths import venv_creator_python
    creator = venv_creator_python()
    if creator:
        return creator
    # If we somehow can't find the bundled python, raise loudly rather
    # than silently invoking Nunba.exe again — that path produces the
    # misleading "duplicate instance" error.  The directory named is the
    # one venv_creator_python searched (python_embed_dir: sys.executable
    # resolved); a HARTOS before 09c1df788 has no python_embed_dir, so
    # the same resolution is spelled out here for it.
    try:
        from core.venv_paths import python_embed_dir
        searched = python_embed_dir()
    except ImportError:
        searched = str(Path(sys.executable).resolve().parent / "python-embed")
    raise RuntimeError(
        f"frozen mode: could not find bundled python interpreter "
        f"under {searched}; refusing to spawn "
        f"{sys.executable!r} which would re-launch the app and "
        f"trigger the duplicate-instance guard."
    )


def _foreign_venv_reason(backend: str) -> str | None:
    """Why ``backend``'s venv was built by an interpreter other than the one
    this process creates venvs with (``core.venv_paths.venv_mismatch``, the
    rule the spawn path applies too), or None.

    Measured 2026-09-25: miniconda-3.11 venvs from a source run were
    adopted by the installed 3.12 app and died with "bad magic number in
    'encodings'".  A HARTOS tree too old to have the rule answers None
    (logged), which is the behaviour before it existed.  Nunba runs
    against whatever HARTOS is installed or cloned, so every name this
    module takes from core.venv_paths that an older tree lacks has a
    fallback (here; _validate_backend_name; _reset_cache_for_tests; the
    python-embed dir in _resolve_venv_creator_python), and
    tests/test_backend_venv_foreign_interpreter.py removes all of them.
    """
    try:
        from core.venv_paths import venv_mismatch
    except ImportError as exc:
        logger.warning("venv %r: core.venv_paths has no venv_mismatch (%s); "
                       "its builder is not checked", backend, exc)
        return None
    return venv_mismatch(backend)


def ensure_venv(backend: str, python_version: str = "3.11") -> Path:
    """Create the venv for `backend` if missing, and return its python exe.

    Idempotent — a second call is a stat-check plus a read of the venv's
    pyvenv.cfg, not a re-create.  A venv another interpreter built
    (core.venv_paths.venv_mismatch) is rebuilt by the installed app, with
    its cached import-probe answers dropped; a source run refuses it with
    the reason instead of deleting the app's venv.

    The ``python_version`` argument is advisory in this base
    implementation (matches the operator-supplied contract) — the venv
    is created with the bundled python interpreter (frozen mode) or
    ``sys.executable`` (dev mode), see ``_resolve_venv_creator_python``.
    Cross-version virtualenv bootstrap is out of scope.  A future
    enhancement can honor the arg by shelling out to pyenv / py -<ver>
    when available.
    """
    _validate_backend_name(backend)
    vpath = venv_path(backend)
    pyexe = _python_exe_in(vpath)

    if pyexe.is_file():
        foreign = _foreign_venv_reason(backend)
        if not foreign:
            _expose_parent_packages(backend)
            return pyexe
        if not getattr(sys, 'frozen', False):
            # A source run shares this store with the installed app on a
            # dev box; deleting the app's venv here would cost it a full
            # reinstall, so say why and stop.
            raise RuntimeError(
                f"{foreign}.  A source run does not replace a venv it did "
                f"not build; set NUNBA_VENV_ROOT_OVERRIDE to give this run "
                f"its own venv store."
            )
        # The installed app owns the store and is the only interpreter
        # whose venvs it can run: rebuild.
        logger.warning("%s; rebuilding it", foreign)
        shutil.rmtree(vpath, ignore_errors=True)
        invalidate_venv_probe_cache(backend)
        if vpath.exists():
            raise RuntimeError(
                f"{foreign}, and it could not be removed for a rebuild "
                f"(a file under {vpath} is in use)"
            )

    vpath.parent.mkdir(parents=True, exist_ok=True)

    # Use the interpreter currently running — the venv inherits its
    # Python version. stdlib venv module is preferred over the third-
    # party virtualenv library because it ships with every Python.
    #
    # `--without-pip` keeps the venv tiny — we install pip manually
    # below only if a caller requests install_into_venv. That matches
    # user expectations on slow disks (don't download pip wheels up
    # front for a venv that might stay empty).
    #
    # Except: on Windows the bundled venv + pip is already cached, so
    # we skip --without-pip to avoid a second ensurepip roundtrip.
    creator_python = _resolve_venv_creator_python()
    cmd = [creator_python, "-m", "venv", str(vpath)]
    logger.info(
        "Creating venv for backend %r at %s (creator=%s)",
        backend, vpath, creator_python,
    )
    try:
        # Hide subprocess console window on Windows via the same helper
        # the rest of tts/ uses. Lazy import so non-Windows hosts don't
        # pay for the module load.
        si = cf = None
        if sys.platform == "win32":
            try:
                from tts._subprocess import hidden_startupinfo

                si, cf = hidden_startupinfo()
            except Exception:
                si = cf = None

        r = subprocess.run(
            cmd, capture_output=True, text=True, timeout=180,
            startupinfo=si, creationflags=cf or 0,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            f"venv creation for {backend!r} timed out after 180s"
        ) from e
    except FileNotFoundError as e:
        raise RuntimeError(
            f"could not spawn {creator_python!r} to create venv: {e}"
        ) from e

    if r.returncode != 0:
        # Clean up a partially-created venv so the next call isn't
        # confused by a half-built directory tree.
        try:
            if vpath.is_dir():
                shutil.rmtree(vpath, ignore_errors=True)
        except Exception:
            pass
        raise RuntimeError(
            f"venv creation failed for {backend!r}: "
            f"rc={r.returncode} stderr={r.stderr[-400:]!r}"
        )

    if not pyexe.is_file():
        raise RuntimeError(
            f"venv created but python exe missing at {pyexe} — "
            f"venv module output: {r.stdout[-400:]!r}"
        )

    logger.info("Venv ready for backend %r (python %s)", backend, pyexe)
    _expose_parent_packages(backend)
    return pyexe


def _expose_parent_packages(backend: str) -> None:
    """Keep the venv's ``nunba_parent_packages.pth`` current, so the worker
    spawned from it can import the HARTOS dispatcher.

    A venv created from python-embed runs isolated (python-embed's
    ``._pth`` applies to it) and ignores PYTHONPATH, so this file is the
    only route to the app packages; measured 2026-09-20 when
    chatterbox_turbo died with ``No module named 'integrations'`` on every
    spawn.  ``core.venv_paths`` owns the writer; HARTOS's spawn path calls
    the same one, so install and spawn can never disagree about what the
    venv sees.  Never raises: a venv that cannot be told is logged and
    fails at spawn with the worker's own error.
    """
    try:
        from core.venv_paths import ensure_parent_packages_visible
    except Exception as exc:
        logger.warning(
            "venv %r: core.venv_paths unavailable, parent packages not "
            "exposed: %s", backend, exc,
        )
        return
    ensure_parent_packages_visible(backend)


# ── install_into_venv ────────────────────────────────────────────────


def _venv_log_path(backend: str) -> Path:
    """The log file path for a backend's pip installs.  A path only: the
    writer (install_into_venv) makes the folder."""
    from core.platform_paths import get_log_dir  # type: ignore

    return Path(get_log_dir()) / f"venv_{backend}.log"


# pip's scripts-not-on-PATH warning resolves every PATH entry; a junction on
# PATH (here OpenAI Codex\bin) raised WinError 448 there and pip rolled the
# whole install back -- chatterbox_turbo failed 14 times on 2026-10-03.
_NO_PATH_SCAN = "--no-warn-script-location"


def _pip_in_venv(pyexe, pip_args: list, timeout: float, si, cf):
    """Run ``<venv python> -m pip <pip_args>`` with a hard timeout.

    Returns the CompletedProcess, or None when it timed out.  On a timeout
    the WHOLE process tree is reaped: a plain kill would leave a grandchild
    (a wheel build) holding the pipes, and communicate() would hang forever,
    the freeze that broke auto-setup.
    """
    proc = subprocess.Popen(
        [str(pyexe), "-m", "pip", *pip_args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        startupinfo=si,
        creationflags=cf or 0,
        # POSIX: own session so the whole tree can be signalled.
        start_new_session=(sys.platform != "win32"),
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_proc_tree(proc)
        try:
            proc.communicate(timeout=15)
        except Exception:
            pass
        return None
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


# ── The torch build this machine's GPU runs ──────────────────────────
#
# An engine's packages come from PyPI, where torch is the CPU build.  Measured
# 2026-12-04: chatterbox_turbo 2.6.0+cpu, f5_tts 2.15.0+cpu, kokoro 2.14.1+cpu,
# and F5 raised "Torch not compiled with CUDA enabled".  So after the packages,
# the setup installs the build of the SAME torch version that this GPU runs
# (package_installer.gpu_torch_builds, the choice the main interpreter's CUDA
# install also asks) by its listed wheel URL, and checks
# torch.cuda.is_available() in the venv.  Any failure puts that version's CPU
# build back, so a voice that works keeps working.  A venv changes only when
# its setup runs install_into_venv; nothing does this at boot.

_TORCH_COMPANIONS = ("torchaudio", "torchvision")

_CUDA_CHECK = ("import sys, torch; "
               "sys.exit(0 if torch.cuda.is_available() else 3)")

# A venv's site-packages -> ((mtime_ns, size) of its torch/version.py, build).
_TORCH_BUILD_SEEN: dict = {}


def gpu_engine_on_cpu_torch(engine: str) -> bool:
    """True when the HARTOS engine registry runs ``engine`` (a registry engine
    id: 'kokoro', 'f5_tts') on the GPU (device GPU_PREFERRED or GPU_ONLY) and
    its own venv holds the CPU torch build: it then runs on the CPU whatever
    room the GPU has, until _swap_in_gpu_torch gives it the GPU build.

    The one predicate for that state (owner 2026-12-06: kokoro on 2.14.1+cpu
    spoke English at a mean of 9.9 s a line; "realtime ... take more priority
    than ladder won engine working via CPU", "all following existing framework
    not a new design"): tts_engine's ladder order puts such a voice after the
    voices that run as they are.  The build is read as _swap_in_gpu_torch
    reads it (package_installer.get_torch_variant on the venv's
    site-packages), once per venv and again only when its torch/version.py
    changes, as a swap or an install rewrites it: a call costs the few stats
    that find the venv and that file.  A CPU_ONLY engine (CPU torch is its own build),
    one with no venv or no torch, or anything that cannot be read answers
    False."""
    try:
        from integrations.channels.media.tts_router import ENGINE_REGISTRY, TTSDevice
        spec = ENGINE_REGISTRY.get(engine)
        if spec is None or spec.device not in (TTSDevice.GPU_PREFERRED, TTSDevice.GPU_ONLY):
            return False
        from core.venv_paths import venv_site_packages
        site = venv_site_packages(engine)
        try:
            st = os.stat(os.path.join(site, "torch", "version.py"))
        except OSError:
            return False  # no venv of its own, or no torch in it
        stamp = (st.st_mtime_ns, st.st_size)
        seen = _TORCH_BUILD_SEEN.get(site)
        if seen is None or seen[0] != stamp:
            from tts import package_installer as pi
            seen = (stamp, pi.get_torch_variant(site))
            _TORCH_BUILD_SEEN[site] = seen
        return seen[1] == "cpu"
    except Exception:
        return False


def _swap_in_gpu_torch(backend: str, pyexe, log_f, si, cf, timeout: float) -> None:
    """Swap the venv's CPU torch for the build of the same version this GPU
    runs (see above).  Never raises and never fails the install.

    Companions (torchaudio, torchvision) are swapped with it only when their
    exact installed version is listed for the same build; otherwise torch
    goes alone.  Room: the download plus the installed files of everything
    swapped may be at most half of the free space, on the venv's drive and on
    pip's temp drive, measured just before.  Says what it did in one INFO line.
    """
    def say(text):
        logger.info("%s", text)
        log_f.write(f"-- {text}\n")
        log_f.flush()

    try:
        from core import platform_paths
        from core.venv_paths import venv_site_packages

        from tts import package_installer as pi
        site = venv_site_packages(backend)
        if pi.get_torch_variant(site) != "cpu":
            return                      # no torch here, or not the CPU build
        if pi._gpu_kind() is None:
            return                      # no GPU to run another build
        installed = {p: pi._version_py(site, p) for p in ("torch",) + _TORCH_COMPANIONS}
        version = installed["torch"].split("+")[0]
        listed = pi.torch_index_builds("torch", version)
        builds = pi.gpu_torch_builds("torch", version, listed=listed)
        cpu_url = listed.get("cpu")
        if not builds or not cpu_url:
            say(f"venv {backend!r} keeps torch {installed['torch']}: "
                + ("no build of it that this GPU runs is listed" if not builds
                   else "its CPU build is not listed, so there is no way back"))
            return
        build, torch_url = builds[0]
        swap = {"torch": (torch_url, cpu_url)}
        for comp in _TORCH_COMPANIONS:
            if not installed.get(comp):
                continue
            comp_listed = pi.torch_index_builds(comp, installed[comp].split("+")[0])
            if comp_listed.get(build) and comp_listed.get("cpu"):
                swap[comp] = (comp_listed[build], comp_listed["cpu"])
        names = " + ".join(f"{p} {installed[p]}" for p in swap)

        need = sum(sum(pi.wheel_sizes(gpu_url)) for gpu_url, _cpu in swap.values())
        free = min(platform_paths.free_bytes(site),
                   platform_paths.free_bytes(tempfile.gettempdir()))
        if need > free / 2:
            say(f"venv {backend!r} keeps {names}: the {build} build needs "
                f"{need / 1e9:.1f} GB at its worst moment, more than half of "
                f"the {free / 1e9:.1f} GB free")
            return

        pip_args = ["install", _NO_PATH_SCAN, "--force-reinstall", "--no-deps",
                    "--no-cache-dir"]
        log_f.write(f"-- GPU torch: {names} -> {build}\n")
        r = _pip_in_venv(pyexe, pip_args + [g for g, _c in swap.values()],
                         timeout, si, cf)
        if r is not None:
            log_f.write((r.stdout or "") + (r.stderr or ""))
        if r is None:
            why = f"pip timed out after {timeout}s"
        elif r.returncode != 0:
            why = f"pip failed (rc={r.returncode})"
        else:
            try:
                rc, _out, err = invoke_in_venv(backend, "torch", [],
                                               timeout=_IMPORT_PROBE_TIMEOUT,
                                               code=_CUDA_CHECK)
            except Exception as exc:  # noqa: BLE001 -- a check that cannot run failed
                rc, err = -1, f"{type(exc).__name__}: {exc}"
            if rc == 0:
                say(f"venv {backend!r}: {names} swapped for the {build} build; "
                    f"CUDA is available in the venv")
                return
            why = f"CUDA was not available in the venv (rc={rc}: {(err or '')[-200:]!r})"

        back = _pip_in_venv(pyexe, pip_args + [c for _g, c in swap.values()],
                            timeout, si, cf)
        if back is not None:
            log_f.write((back.stdout or "") + (back.stderr or ""))
        restored = ("put back" if back is not None and back.returncode == 0
                    else "NOT put back (" + ("timed out" if back is None
                                            else f"rc={back.returncode}") + ")")
        say(f"venv {backend!r} keeps the CPU build of {names}: tried {build}, "
            f"{why}; CPU build {restored}")
    except Exception as exc:  # noqa: BLE001 -- the voice's install goes on
        say(f"venv {backend!r}: GPU torch build not tried "
            f"({type(exc).__name__}: {exc}); its torch is unchanged")


def install_into_venv(
    backend: str,
    packages: list[str],
    timeout_per_package: int = 1800,
) -> tuple[bool, str]:
    """pip-install a list of packages into the backend's venv.

    Returns ``(ok, message)``. ``ok`` is True iff every pip invocation
    exited 0 AND the resulting import name is find_spec-able inside the
    venv (verified via invoke_in_venv).

    Each package install is streamed to venv_<backend>.log in the log
    folder (_venv_log_path) for post-hoc debugging.

    The per-package timeout defaults to 30 minutes because parler-tts
    and torch are 2GB+ downloads on slow mirrors.

    When the packages bring a CPU torch and this machine has a GPU, the
    same torch version's GPU build is swapped in before the import check
    (_swap_in_gpu_torch); any failure there keeps the CPU build.
    """
    _validate_backend_name(backend)
    if not packages:
        return True, f"no packages requested for {backend}"

    # DRY: use the same spec→import-name stripper as package_installer.
    # If the import fails (pure-Nunba env without HARTOS tts present),
    # a local shim does the best-effort parse.
    try:
        from tts.package_installer import _canonical_import_name  # type: ignore
    except Exception:
        import re

        def _canonical_import_name(pkg_spec: str) -> str:  # noqa: N802
            bare = re.split(r"[<>=!~]", pkg_spec, maxsplit=1)[0].strip()
            return bare.replace("-", "_")

    pyexe = ensure_venv(backend)
    log_path = _venv_log_path(backend)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    logger.info(
        "Installing %d package(s) into venv %r: %s",
        len(packages),
        backend,
        packages,
    )

    with open(log_path, "a", encoding="utf-8") as log_f:
        log_f.write(f"\n===== {time.strftime('%Y-%m-%dT%H:%M:%S')} install {packages} =====\n")
        # Diagnostic header: pyexe + cwd + sys.platform — required for
        # #82.  The 2026-04-29 indic_parler install log was 234 bytes
        # (banner only, no pip output) — root cause was a non-Timeout
        # exception raised in the subprocess.run below that NEVER got
        # logged (only TimeoutExpired was caught).  Logging pyexe up
        # front means a FileNotFoundError / OSError leaves diagnostic
        # context behind even if the subprocess raises before its
        # output makes it to disk.
        log_f.write(
            f"-- pyexe={str(pyexe)!r} exists={os.path.exists(str(pyexe))} "
            f"platform={sys.platform!r} packages_count={len(packages)}\n"
        )
        log_f.flush()

        si = cf = None
        if sys.platform == "win32":
            try:
                from tts._subprocess import hidden_startupinfo

                si, cf = hidden_startupinfo()
            except Exception:
                si = cf = None

        # Upgrade pip + setuptools + wheel.  All three are required:
        #   pip:        recent versions resolve wheels for parler-tts
        #               sdist deps (sentencepiece, descript-audio-codec).
        #   setuptools: chatterbox-tts pulls antlr4-python3-runtime==4.9.3,
        #               an old PEP 517 sdist whose default backend is
        #               ``setuptools.build_meta``.  Pip's build-isolation
        #               env tries to import that backend; if setuptools
        #               isn't installable into the parent venv (the
        #               source pip uses as a fallback when the isolation
        #               env's setuptools resolution is incomplete), the
        #               build aborts with ``BackendUnavailable: Cannot
        #               import 'setuptools.build_meta'``.  Pre-installing
        #               setuptools here covers that fallback path.
        #   wheel:      installs cleanly when sdists ARE built.
        try:
            up = subprocess.run(
                [str(pyexe), "-m", "pip", "install", _NO_PATH_SCAN, "--upgrade",
                 "pip", "setuptools", "wheel"],
                capture_output=True,
                text=True,
                timeout=300,
                startupinfo=si,
                creationflags=cf or 0,
            )
            log_f.write(f"-- pip+setuptools+wheel upgrade rc={up.returncode}\n")
            log_f.write(up.stdout or "")
            log_f.write(up.stderr or "")
            log_f.flush()
        except subprocess.TimeoutExpired:
            log_f.write("-- pip+setuptools+wheel upgrade TIMEOUT (300s) — continuing\n")
            log_f.flush()
        except Exception as _up_err:
            # CATCH-ALL for #82 — pre-fix the subprocess.run raising
            # FileNotFoundError (pyexe missing) or OSError left zero
            # forensic trace.  Now we log the exception type + message
            # AND continue (return False with msg) so the upstream
            # caller can dispatch self-heal via #102's wiring.
            import traceback as _tb
            log_f.write(
                f"-- pip+setuptools+wheel upgrade FAILED with non-timeout "
                f"exception: {type(_up_err).__name__}: {_up_err}\n"
            )
            log_f.write(f"-- traceback:\n{_tb.format_exc()}\n")
            log_f.flush()
            return (
                False,
                f"pip pre-upgrade failed: {type(_up_err).__name__}: "
                f"{_up_err} (see {log_path})"
            )

        # Install packages one-by-one so a failure localises to the
        # offending spec. Retry transient failures (network blip, mirror
        # 5xx) with exponential backoff before giving up — full venv
        # rebuild on a single flake costs the user 5+ minutes.
        import random as _random
        _MAX_PIP_ATTEMPTS = 3
        _RETRY_RC = {1, 2}  # generic pip failures (network, hash mismatch)
        # A failure pip names as one that repeats (the package's own build
        # step cannot list its requirements) is not retried (#273: melotts
        # 0.1.1 ends "Failed to build 'melotts' when getting requirements to
        # build wheel" on every try).  HARTOS's catalog owns the list and
        # keeps such a failure for the build.
        try:
            from integrations.service_tools.model_catalog import lasting_install_error
        except ImportError as exc:
            logger.debug(
                "HARTOS has no lasting_install_error (%s); a failing pip run "
                "is retried as before", exc)

            def lasting_install_error(text):  # noqa: N802 - no HARTOS: retry as before
                return ''
        for pkg in packages:
            log_f.write(f"\n-- installing {pkg!r}\n")
            log_f.flush()
            r = None
            lasting = ''
            for attempt in range(1, _MAX_PIP_ATTEMPTS + 1):
                r = _pip_in_venv(pyexe, ["install", _NO_PATH_SCAN, pkg],
                                 timeout_per_package, si, cf)
                if r is None:
                    msg = f"pip install {pkg!r} timed out after {timeout_per_package}s"
                    log_f.write(msg + "\n")
                    return False, msg
                log_f.write(r.stdout or "")
                log_f.write(r.stderr or "")
                if r.returncode == 0:
                    break
                lasting = lasting_install_error(f"{r.stdout or ''}\n{r.stderr or ''}")
                if (attempt >= _MAX_PIP_ATTEMPTS or r.returncode not in _RETRY_RC
                        or lasting):
                    break
                # Exp backoff with jitter — 2s, 4s, 8s ± up to 25%.
                backoff = (2 ** attempt) * (1.0 + _random.uniform(-0.25, 0.25))
                log_f.write(
                    f"-- attempt {attempt}/{_MAX_PIP_ATTEMPTS} rc={r.returncode}; "
                    f"retrying in {backoff:.1f}s\n"
                )
                log_f.flush()
                time.sleep(backoff)
            log_f.flush()
            if r is None or r.returncode != 0:
                return False, (
                    f"pip install {pkg!r} failed after "
                    f"{attempt} attempt{'' if attempt == 1 else 's'}"
                    + (f" ({lasting}: fails the same way on every try)"
                       if lasting else "")
                    + ": "
                    f"rc={getattr(r, 'returncode', '?')} "
                    f"tail={(getattr(r, 'stderr', '') or '')[-400:]!r}"
                )

        # The torch build this GPU runs, before the import check below so
        # that check covers the torch the voice will load.
        _swap_in_gpu_torch(backend, pyexe, log_f, si, cf, timeout_per_package)

        # Verify importability inside the venv. For each pip spec, strip
        # to the import name and try `python -c "import <name>"`.
        for pkg in packages:
            mod = _canonical_import_name(pkg)
            rc, out, err = invoke_in_venv(
                backend,
                mod,
                ["--version-probe"],
                timeout=_IMPORT_PROBE_TIMEOUT,
                _probe_mode=True,
            )
            log_f.write(
                f"-- verify import {mod!r} rc={rc} out={out[:60]!r} "
                f"err={err[:120]!r}\n"
            )
            if rc != 0:
                return False, (
                    f"package {pkg!r} installed but import {mod!r} "
                    f"failed: {err[-400:]!r}"
                )

    # A successful install is the one transition that can flip this backend from
    # "cannot import" to "can" — drop the cached probe so the UI reflects it on
    # the very next poll instead of up to _VENV_PROBE_TTL_S later.
    #
    # Only the success path invalidates, deliberately.  The failure returns above
    # leave the venv unimportable, which is exactly what any cached value already
    # says; and if a partial install broke a previously-healthy venv, the TTL
    # bounds that staleness without needing four more call sites.
    invalidate_venv_probe_cache(backend)
    return True, f"installed {len(packages)} package(s) into venv {backend!r}"


# ── install_in_background ────────────────────────────────────────────
#
# install_into_venv can take minutes (pip, per package up to 30).  A caller
# that must not wait -- HARTOS's trending-songs job runs inside the agent
# daemon's tick, which starts no thread of its own (owner ruling U6) --
# hands the install off here and asks background_install how it went on a
# later tick.  The install itself is install_into_venv: one way a backend
# venv gets its packages, whoever asks.  _background_installs dedupes asks
# inside this process; across processes the install holds the same file
# lock install_backend_full takes (tts.package_installer._acquire_file_lock
# 'install_<backend>'), so two processes never pip into one venv at once.
# That lock's own rules apply: one older than _INSTALL_LOCK_STALE_S is taken
# over, and so is one whose holder is not alive -- which only Windows checks
# (tasklist); on macOS and Linux the check cannot run and every lock is
# taken over, so there the lock does not hold yet.

_background_lock = threading.Lock()
# backend -> {'running', 'ok', 'message', 'started_at', 'finished_at'} of
# this process's last install_in_background of it.  One entry per backend
# name ever asked (bounded by the backends that exist).
_background_installs: dict[str, dict] = {}


def install_in_background(backend: str, packages: list[str]) -> str:
    """Run ``install_into_venv(backend, packages)`` on its own daemon thread
    and return at once: ``'started'``, or ``'running'`` when an install of
    this backend is already in flight (nothing new is started then).

    ``background_install(backend)`` reports how it went: a failure when
    another process holds this venv's install lock (nothing is installed
    beside it; ask again later).  Raises ValueError for an unsafe backend
    name or an empty package list, before anything starts.
    """
    _validate_backend_name(backend)
    specs = [str(p) for p in (packages or []) if str(p).strip()]
    if not specs:
        raise ValueError(f"no packages to install into venv {backend!r}")
    with _background_lock:
        current = _background_installs.get(backend)
        if current is not None and current["running"]:
            return "running"
        record = {"running": True, "ok": None, "message": "",
                  "started_at": time.time(), "finished_at": None}
        _background_installs[backend] = record

    def _run() -> None:
        lock_name = f"install_{backend}"
        try:
            from tts.package_installer import _acquire_file_lock, _release_file_lock
            if not _acquire_file_lock(lock_name):
                ok, message = False, (f"venv {backend!r} is being installed by another "
                                      f"process; not installed alongside it")
            else:
                try:
                    ok, message = install_into_venv(backend, specs)
                finally:
                    _release_file_lock(lock_name)
        except Exception as exc:  # noqa: BLE001 -- reported, never lost
            logger.warning("background install of venv %r failed: %s", backend, exc,
                           exc_info=True)
            ok, message = False, f"{type(exc).__name__}: {exc}"
        with _background_lock:
            record.update(running=False, ok=bool(ok), message=str(message)[-400:],
                          finished_at=time.time())
        logger.info("background install of venv %r: %s", backend,
                    "done" if ok else f"failed ({str(message)[-200:]})")

    threading.Thread(target=_run, name=f"venv-install-{backend}", daemon=True).start()
    return "started"


def background_install(backend: str) -> dict | None:
    """A copy of this process's last ``install_in_background(backend)``:
    ``{'running', 'ok' (None while running), 'message', 'started_at',
    'finished_at'}``, or None when none was asked for (an unsafe name
    included)."""
    with _background_lock:
        record = _background_installs.get(backend)
        return dict(record) if record is not None else None


# ── invoke_in_venv ───────────────────────────────────────────────────


def invoke_in_venv(
    backend: str,
    module: str,
    args: list[str],
    timeout: int = 120,
    _probe_mode: bool = False,
    code: str | None = None,
) -> tuple[int, str, str]:
    """Run ``python -m <module> <args>`` inside the backend venv.

    Returns (returncode, stdout, stderr). Raises only on the absence of
    the venv python itself — every other failure surfaces as a non-zero
    returncode so callers can pattern-match.

    When ``_probe_mode`` is True, runs ``python -c "import <module>"``
    instead (used by install_into_venv's verify step). Keeps the
    import-probe contract DRY across callers.  When ``code`` is given,
    runs ``python -c <code>`` (install_into_venv's CUDA check of torch).
    """
    _validate_backend_name(backend)
    pyexe = ensure_venv(backend)

    if code is not None:
        cmd = [str(pyexe), "-c", code]
    elif _probe_mode:
        cmd = [str(pyexe), "-c", f"import {module}"]
    else:
        cmd = [str(pyexe), "-u", "-m", module, *args]

    si = cf = None
    if sys.platform == "win32":
        try:
            from tts._subprocess import hidden_startupinfo

            si, cf = hidden_startupinfo()
        except Exception:
            si = cf = None

    try:
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            startupinfo=si,
            creationflags=cf or 0,
        )
    except subprocess.TimeoutExpired as e:
        return (
            124,
            e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or ""),
            f"invoke_in_venv({backend!r},{module!r}) timed out after {timeout}s",
        )
    return r.returncode, r.stdout or "", r.stderr or ""


# ── is_venv_healthy ─────────────────────────────────────────────────

# The import probe below spawns the venv's own python and imports a package —
# for indic_parler that means transformers + torch, ~1.2s a go.  `/tts/engines`
# calls this once per venv-backed backend (8 of them), so an uncached probe cost
# a MEASURED 9-20s per request on the shipped build 2026-08-04 (16.29 / 9.43 /
# 9.22s, against <= 1.06s for every other GET route).
#
# A venv's importability only changes when something installs into or wipes it,
# and both of those invalidate explicitly below.  The TTL is just a ceiling on
# staleness if some other path mutates a venv without saying so.
#
# Same fix shape as #597 (/api/admin/models 23.08s -> 0.24s, llama/llama_config.py).
#
# 60s proved too small a ceiling in practice (#608): the admin models page and
# TTS settings both re-hit /tts/engines minutes apart, so users kept landing on
# the 13.5-43s cold path.  The invalidation audit for #608 confirmed every venv
# mutation path calls invalidate_venv_probe_cache() explicitly, so the TTL
# carries no correctness weight — 10 minutes keeps the worst silent-mutation
# staleness bounded while making repeat visits warm.
_VENV_PROBE_TTL_S = 600.0

# (backend, probe_module) -> (monotonic_stamp, healthy).  ABSENCE means "never
# probed" — deliberately not a 0.0 stamp: time.monotonic() is uptime-based, so
# on a freshly-booted box `now - 0.0` can look like a fresh entry and hand back
# an answer before any probe ran (the 5fa1ca01 sentinel bug, caught in review).
_venv_probe_cache: dict[tuple[str, str], tuple[float, bool]] = {}


def invalidate_venv_probe_cache(backend: str | None = None) -> None:
    """Drop cached import-probe results — all, or just one backend's.

    Called from every site that changes what a venv can import, so the cache
    never outlives the truth: ensure_venv, install_into_venv, wipe_venv.
    """
    if backend is None:
        _venv_probe_cache.clear()
        return
    for key in [k for k in _venv_probe_cache if k[0] == backend]:
        del _venv_probe_cache[key]


def is_venv_healthy(backend: str, probe_module: str | None = None) -> bool:
    """Return True iff the backend venv exists and can import its main module.

    The ``probe_module`` is the canonical import name (e.g. ``parler_tts``,
    ``chatterbox``). If not supplied, the check only validates that the
    venv's python exe exists — use this when a caller just wants to
    know "has the backend venv been created?".
    """
    try:
        _validate_backend_name(backend)
    except ValueError:
        return False
    vpath = venv_path(backend)
    pyexe = _python_exe_in(vpath)
    if not pyexe.is_file():
        return False
    # Like the file check, never cached: a venv another interpreter built
    # is not one this app can run, whatever it can import.
    if _foreign_venv_reason(backend):
        return False
    if probe_module is None:
        return True

    # NOTE the ordering: the pyexe.is_file() gate above is deliberately OUTSIDE
    # the cache.  A wiped venv is then seen immediately rather than TTL seconds
    # later — only the "can it import" answer is worth caching, never "does it
    # exist".
    key = (backend, probe_module)
    now = time.monotonic()
    cached = _venv_probe_cache.get(key)
    if cached is not None and (now - cached[0]) < _VENV_PROBE_TTL_S:
        return cached[1]

    rc, _, _ = invoke_in_venv(
        backend, probe_module, [], timeout=_IMPORT_PROBE_TIMEOUT,
        _probe_mode=True,
    )
    healthy = rc == 0
    # Cache the negative too: a FAILING probe is the slow one, because it waits
    # out the whole import before erroring.
    _venv_probe_cache[key] = (now, healthy)
    return healthy


# ── wipe_venv ────────────────────────────────────────────────────────


def wipe_venv(backend: str) -> None:
    """Delete a backend's venv. Used by Forget-Me and admin reinstall.

    No-op if the venv doesn't exist. Never raises — a failure to delete
    shouldn't block the user's Forget-Me journey.
    """
    try:
        _validate_backend_name(backend)
    except ValueError:
        return
    vpath = venv_path(backend)
    if not vpath.is_dir():
        return
    logger.info("Wiping venv for backend %r at %s", backend, vpath)
    shutil.rmtree(vpath, ignore_errors=True)
    # Forget-Me / admin reinstall just deleted the venv.  The `pyexe.is_file()`
    # gate in is_venv_healthy already reports this immediately (it is not
    # cached), but drop the stale probe entry too so a re-install cannot be
    # answered from a pre-wipe result.
    #
    # ensure_venv is intentionally NOT wired: creating an empty venv cannot make
    # a probe module importable, and a wipe->recreate cycle is already covered
    # here.
    invalidate_venv_probe_cache(backend)
