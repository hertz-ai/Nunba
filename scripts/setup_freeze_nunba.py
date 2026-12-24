"""
setup_freeze_nunba.py - Creates Nunba executable

Nunba: A Friend, A Well Wisher, Your LocalMind
Connect to Hivemind with your friends' agents.
"""
import compileall
import glob
import os
import shutil
import sys

# ── Fix transformers frozenset crash before cx_Freeze traces it ──
# transformers/__init__.py line 772: import_structure[frozenset({})].update(...)
# fails in cx_Freeze frozen builds. Patch the source file to use .setdefault().
try:
    import importlib.util as _ilu_patch
    _tf_spec = _ilu_patch.find_spec('transformers')
    if _tf_spec and _tf_spec.origin:
        with open(_tf_spec.origin, encoding='utf-8') as _f:
            _src = _f.read()
        _bad = 'import_structure[frozenset({})].update(_import_structure)'
        if _bad in _src:
            _src = _src.replace(_bad,
                'import_structure.setdefault(frozenset({}), {}).update(_import_structure)')
            with open(_tf_spec.origin, 'w', encoding='utf-8') as _f:
                _f.write(_src)
            print("Patched transformers/__init__.py: frozenset fix applied")
except Exception as _e:
    print(f"WARNING: Could not patch transformers: {_e}")

# ── Defang transformers' packages_distributions() module-load scan ──
# transformers/utils/import_utils.py:45 does
#     PACKAGE_DISTRIBUTION_MAPPING = importlib.metadata.packages_distributions()
# at module-import time, with NO guard.  packages_distributions() walks
# every *.dist-info/METADATA in site-packages and accesses
# `dist.metadata['Name']`.  If ANY one dist-info is corrupt (METADATA
# missing or being concurrently rewritten by pip), this raises
# KeyError('Name') → transformers fails to import → langchain →
# hart_intelligence → Tier-1 HARTOS dies → agent daemon never starts →
# Admin Agent Dashboard shows empty.
#
# Regression 2026-04-26: a transient corrupt dist-info killed Tier-1 init
# at boot; the dashboard stayed empty for the rest of the process
# lifetime because Tier-1 init is one-shot and transformers' module-level
# globals are populated only once.
#
# The patch wraps that single line in a try/except that falls back to an
# empty mapping.  Auto-docstring lookups against the empty mapping return
# best-effort generic distribution-name guesses — strictly worse than the
# canonical map but vastly better than a hard crash that takes down the
# entire HARTOS Tier-1.
try:
    import importlib.util as _ilu_iu
    _iu_spec = _ilu_iu.find_spec('transformers.utils.import_utils')
    if _iu_spec and _iu_spec.origin:
        with open(_iu_spec.origin, encoding='utf-8') as _f:
            _iu_src = _f.read()
        _iu_bad = 'PACKAGE_DISTRIBUTION_MAPPING = importlib.metadata.packages_distributions()'
        _iu_good = (
            'try:\n'
            '    PACKAGE_DISTRIBUTION_MAPPING = importlib.metadata.packages_distributions()\n'
            'except Exception:\n'
            '    # Corrupt dist-info / pip race — degrade gracefully so the\n'
            '    # whole HARTOS Tier-1 import does not crash on a single bad METADATA.\n'
            '    PACKAGE_DISTRIBUTION_MAPPING = {}'
        )
        if _iu_bad in _iu_src and _iu_good not in _iu_src:
            _iu_src = _iu_src.replace(_iu_bad, _iu_good)
            with open(_iu_spec.origin, 'w', encoding='utf-8') as _f:
                _f.write(_iu_src)
            print("Patched transformers/utils/import_utils.py: packages_distributions() guarded")
except Exception as _e2:
    print(f"WARNING: Could not patch transformers import_utils: {_e2}")
import py_compile

# hevolveai/embodied_ai pull in torch/transformers which cause cx_Freeze
# import recursion. Block them from being importable during the build —
# they're bundled via python-embed, not cx_Freeze.
# 1. Remove editable src paths
_hevolveai_src = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', '..', 'hevolveai', 'src'))
if _hevolveai_src in sys.path:
    sys.path.remove(_hevolveai_src)
    print("Removed hevolveai/src from sys.path")

# 2. Block wheel-installed hevolveai/embodied_ai from being found
#    by removing their packages from sys.modules and making them unfindable
for _block_pkg in ('hevolveai', 'embodied_ai'):
    if _block_pkg in sys.modules:
        del sys.modules[_block_pkg]
    # Remove any site-packages paths that contain these packages
    _to_remove = [p for p in sys.path
                  if os.path.isdir(os.path.join(p, _block_pkg))]
    for p in _to_remove:
        # Don't remove the whole site-packages — just ensure cx_Freeze
        # can't trace into these specific packages
        pass  # handled by excludes list below

sys.setrecursionlimit(5000)  # safety margin for deep import chains

from cx_Freeze import Executable, bdist_msi, setup

# Ensure current directory is in path for module discovery
if os.getcwd() not in sys.path:
    sys.path.append(os.getcwd())

# Import version from centralized deps.py
_scripts_dir = os.path.dirname(os.path.abspath(__file__))
if _scripts_dir not in sys.path:
    sys.path.insert(0, _scripts_dir)
from deps import tracked_files, version_short, version_win32

# ── Auto-install sibling project editable deps ──────────────────
# Ensures HARTOS, hevolveai, hevolve-database, agent-ledger are
# pip-installed from sibling directories BEFORE cx_Freeze traces imports.
# Uses --no-deps to avoid git clone failures for private repos.
_project_root = os.path.normpath(os.path.join(_scripts_dir, '..', '..'))
_sibling_editable_deps = [
    ('HARTOS', 'hart-backend'),
    ('hevolveai', 'hevolveai'),
    ('Hevolve_Database', 'hevolve-database'),
    ('HARTOS/agent-ledger-opensource', 'agent-ledger'),
]
for _sib_dir, _pkg_name in _sibling_editable_deps:
    _sib_path = os.path.join(_project_root, _sib_dir)
    if not os.path.isdir(_sib_path):
        continue
    # Check if already installed from this path
    import subprocess as _sp
    try:
        _pip_show = _sp.run(
            [sys.executable, '-m', 'pip', 'show', _pkg_name],
            capture_output=True, text=True, timeout=10)
        _current_loc = ''
        for _line in _pip_show.stdout.splitlines():
            if _line.startswith('Editable project location:'):
                _current_loc = _line.split(':', 1)[1].strip()
        _expected = os.path.normpath(_sib_path)
        if _current_loc and os.path.normpath(_current_loc) == _expected:
            continue  # already installed from correct path
    except Exception:
        pass
    # Clean stale build/ directory — Windows keeps file locks on
    # build/lib/ and build/bdist.win-amd64/ from previous pip builds,
    # causing WinError 32 on subsequent installs.
    _build_dir = os.path.join(_sib_path, 'build')
    if os.path.isdir(_build_dir):
        try:
            shutil.rmtree(_build_dir)
            print(f"  Cleaned stale {_build_dir}")
        except OSError:
            # If rmtree fails (locked files), try per-file removal
            for _broot, _bdirs, _bfiles in os.walk(_build_dir, topdown=False):
                for _bf in _bfiles:
                    try:
                        os.remove(os.path.join(_broot, _bf))
                    except OSError:
                        pass
                for _bd in _bdirs:
                    try:
                        os.rmdir(os.path.join(_broot, _bd))
                    except OSError:
                        pass
            try:
                os.rmdir(_build_dir)
            except OSError:
                print(f"  Warning: could not fully clean {_build_dir}")
    # Install editable (no deps — avoids git clone failures)
    print(f"Auto-installing {_pkg_name} from {_sib_path}...")
    # --no-build-isolation: this .venv already has setuptools/wheel, so don't
    # let pip spin up a fresh isolated build env and FETCH the build backend
    # from PyPI — that network round-trip (plus the PEP 660 editable build) is
    # what blew past the old 300s cap on a cold/busy/throttled box and failed
    # the whole freeze with TimeoutExpired (2026-05-31).  --no-deps already
    # skips dependency resolution; build isolation is the separate slow part.
    _editable_cmd = [sys.executable, '-m', 'pip', 'install', '-e', _sib_path,
                     '--no-deps', '--no-build-isolation', '--quiet']
    _result = _sp.run(_editable_cmd, capture_output=True, text=True, timeout=600)
    if _result.returncode != 0:
        # Retry once after aggressive build cleanup
        print(f"  Retry: cleaning build artifacts and reinstalling {_pkg_name}...")
        for _stale in ('build', 'dist', f'{_pkg_name.replace("-","_")}.egg-info'):
            _stale_path = os.path.join(_sib_path, _stale)
            if os.path.isdir(_stale_path):
                shutil.rmtree(_stale_path, ignore_errors=True)
        _result = _sp.run(_editable_cmd, capture_output=True, text=True, timeout=600)
        if _result.returncode != 0:
            print(f"  WARNING: {_pkg_name} install failed: {_result.stderr.strip()}")
print("Sibling deps verified")

# Find the location of zlib.dll in the Python installation
def find_zlib_dll():
    python_dir = os.path.dirname(sys.executable)
    possible_paths = [
        os.path.join(python_dir, 'zlib.dll'),
        os.path.join(python_dir, 'DLLs', 'zlib.dll'),
        os.path.join(python_dir, 'lib', 'zlib.dll'),
    ]

    site_packages = glob.glob(os.path.join(python_dir, 'lib', 'site-packages', '*'))
    site_packages.extend(glob.glob(os.path.join(python_dir, 'Lib', 'site-packages', '*')))

    for path in possible_paths:
        if os.path.exists(path):
            print(f"Found zlib.dll at: {path}")
            return path

    for path_dir in os.environ.get('PATH', '').split(os.pathsep):
        dll_path = os.path.join(path_dir, 'zlib.dll')
        if os.path.exists(dll_path):
            print(f"Found zlib.dll at: {dll_path}")
            return dll_path
    print("Warning: zlib.dll not found in common locations")
    return None

zlib_path = find_zlib_dll()

def find_pycparser_source():
    """Find pycparser source directory and return path for inclusion"""
    try:
        import pycparser
        pycparser_dir = os.path.dirname(pycparser.__file__)
        if os.path.exists(pycparser_dir):
            print(f"Found pycparser at: {pycparser_dir}")
            return pycparser_dir
    except ImportError:
        pass
    return None

pycparser_source = find_pycparser_source()

def _pad_to_square(img):
    """Pad a non-square image onto a transparent square canvas, centered."""
    from PIL import Image as _Image
    w, h = img.size
    if w == h:
        return img
    side = max(w, h)
    square = _Image.new('RGBA', (side, side), (0, 0, 0, 0))
    square.paste(img, ((side - w) // 2, (side - h) // 2),
                 img if img.mode == 'RGBA' else None)
    return square


def ensure_icon_exists(force=False):
    if not force and os.path.exists("app.ico"):
        return "app.ico"

    # Try Nunba logo first, then fallback to old logo
    logo_files = ["Nunba_Logo.png", "Product_Hevolve_Logo.png"]

    for logo_file in logo_files:
        if os.path.exists(logo_file):
            try:
                from PIL import Image

                img = Image.open(logo_file)
                if img.mode != 'RGBA':
                    img = img.convert('RGBA')
                # Pad to square so the icon isn't squashed
                img = _pad_to_square(img)
                # Largest first — PIL ICO writer uses first image as primary
                icon_sizes = [(256,256), (128,128), (64,64), (48,48), (32,32), (16,16)]
                img_list = [img.resize(sz, Image.LANCZOS) for sz in icon_sizes]

                img_list[0].save(
                    "app.ico",
                    format="ICO",
                    append_images=img_list[1:]
                )
                print(f"Successfully converted {logo_file} to app.ico ({img.size[0]}x{img.size[1]} padded)")
                return "app.ico"
            except Exception as e:
                print(f"Error converting logo to ico: {str(e)}")

    return None

icon_path = ensure_icon_exists()

def ensure_manifest_exists():
    manifest_content = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity type="win32" name="Nunba" version="{version_win32()}"/>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security>
      <requestedPrivileges>
        <requestedExecutionLevel level="requireAdministrator" uiAccess="false"/>
      </requestedPrivileges>
    </security>
  </trustInfo>
</assembly>"""

    manifest_path = 'nunba.manifest'

    if not os.path.exists(manifest_path):
        with open(manifest_path, 'w') as f:
            f.write(manifest_content)
        print(f"Created manifest file at: {manifest_path}")

    return manifest_path

manifest_path = ensure_manifest_exists()

build_exe_options = {
    "packages": [
        "os",
        "sys",
        "flask",
        "threading",
        "logging",
        "webview",
        "argparse",
        "importlib",
        "traceback",
        "json",
        "time",
        "ctypes",
        "pathlib",
        "shutil",
        "winreg",
        # torch 2.10 imports stdlib unittest during its OWN init
        # (torch/utils/_config_module.py:10, reached via torch.nested ->
        # torch.fx).  torch resolves from python-embed at runtime, so the
        # tracer never sees that import — unittest must be FORCED in, or a
        # fresh lib/ ships without it and the frozen exe lands on Tier-3
        # (measured 2026-08-21; see the excludes note further down).
        "unittest",
        # onnxruntime — REQUIRED by the bundled Piper TTS (the last-resort
        # CPU voice engine): piper.PiperVoice runs inference through
        # onnxruntime, importing it lazily, so the static tracer never sees
        # the dependency.  It MUST be force-included here for the frozen
        # app interpreter.  Without it the app has no matching onnxruntime
        # and falls through to the 3.12 copy under python-embed/ (bundled
        # for the TTS subprocess workers), whose onnxruntime_pybind11_state
        # .pyd is a different ABI — so the import dies with "DLL load failed
        # ... The specified module could not be found", every Piper synth
        # returns no audio, and voice is dead in the shipped build even
        # though standalone `python-embed\python.exe -c "import onnxruntime"`
        # works.  Keep it OUT of excludes[] and IN zip_exclude_packages[]
        # (its .pyd + capi/*.dll cannot run from inside library.zip).
        "onnxruntime",
        "tkinter",  # Full package tree — ensures messagebox, filedialog etc. are included
        "flask_cors",
        "pyautogui",
        "PIL",
        # PyYAML — MUST be declared as a FULL package tree, not left to the tracer.
        #
        # THIS WAS SILENTLY BREAKING PRODUCTION. langchain_classic imports yaml,
        # and the tracer pulled in yaml/__init__.py but NOT its submodules, so the
        # frozen build raised `No module named 'yaml.error'` the moment
        # langchain_classic was imported. hart_intelligence_entry catches that and
        # logs "langchain_classic unavailable (No module named 'yaml.error') —
        # backend boots WITHOUT the langchain chat path", then carries on. The
        # result: every shipped build has been running its non-langchain fallback
        # with only an ERROR line to show for it.
        #
        # Confirmed live in ~/Documents/Nunba/logs/frozen_debug.log on 2026-08-08
        # (44 occurrences). Note the DEV venv fails the same import for a totally
        # different reason (langchain_classic simply not installed) — same symptom
        # line, different cause, so do not use one to diagnose the other.
        #
        # `yaml` was not declared ANYWHERE in this file before this entry. That is
        # Gate 6 of the change protocol: cx_Freeze's tracer misses runtime-dynamic
        # imports, so a package a bundled module needs must be listed explicitly.
        "yaml",
        # langchain_classic uses __getattr__ + create_importer for lazy imports.
        # cx_Freeze can't trace importlib.import_module() calls at runtime,
        # so include the full package trees to ensure all submodules are available.
        "langchain_classic",
        "langchain_core",
        # langchain_core.language_models/__init__.py uses `import_attr` from
        # langchain_core._import_utils to lazy-load classes like
        # LanguageModelOutput from `.base`.  cx_Freeze sometimes fails to
        # follow that lazy chain even when the parent package is listed,
        # producing the 2026-05-14 build-windows failure (run
        # 25855122044/build-windows): `ImportError: cannot import name
        # 'LanguageModelOutput' from 'langchain_core.language_models'`.
        # Listing the submodules explicitly forces cx_Freeze to compile
        # each .py into the bundle, so the lazy attribute resolution at
        # runtime always finds its target.
        "langchain_core.language_models",
        "langchain_core.language_models.base",
        "langchain_core.language_models.chat_models",
        "langchain_core.language_models.llms",
        "langchain_core.language_models.fake",
        "langchain_core.language_models.fake_chat_models",
        "langchain_core._import_utils",
        # Direct transitive deps of language_models.base — without these
        # explicitly listed, cx_Freeze ships base.py but its module-level
        # `from langchain_core.runnables import Runnable` fails at runtime
        # because the runnables subpackage isn't fully traced, which then
        # raises ImportError during `from .base import LanguageModelOutput`
        # in __init__.py — surfacing on the frozen binary as the
        # 25998831438/build-windows + build-macos validate failure
        # 'cannot import name LanguageModelOutput from langchain_core.
        # language_models'.  Listing the parent subpackages forces the
        # full subtree into the bundle.
        "langchain_core._api",
        "langchain_core.messages",
        "langchain_core.prompt_values",
        # langchain_core.pydantic_v1 omitted: cx_Freeze's tracer can't
        # resolve it (run 26011572288/build-windows ImportError on
        # exactly this name) even though it exists on disk and is a
        # valid Python subpackage.  The pydantic_v1 shim does
        # ``from pydantic.v1 import *`` at the top — the wildcard import
        # is opaque to cx_Freeze's static analyser.  We let
        # ``base.py``'s consumers fall through to the runtime
        # ``from pydantic import *`` fallback inside pydantic_v1/__init__
        # instead; pydantic itself is already bundled via the implicit
        # langchain_core requirements chain.
        "langchain_core.runnables",
        "langchain_core.utils",
        "langchain_core.outputs",
        "langchain_core.callbacks",
        "langchain_core.tracers",
        "io",
        "uuid",
        "subprocess",
        "shlex",
        "win10toast",
        "pystray",
        "pyperclip",
        "waitress",
        "requests",
        # requests' char-detection dependency.  cx_Freeze's tracer misses
        # charset_normalizer on macOS (witnessed 2026-05-14 build run
        # 25842004495/build-macos: post-build Nunba --validate emits
        # `RequestsDependencyWarning: Unable to find acceptable character
        # detection dependency` and exits 1 because requests' import
        # fails downstream).  Listing it explicitly forces bundling.
        # idna + certifi follow the same pattern — declare them all so
        # `import requests` + TLS verification both succeed in the
        # frozen binary across all three OSes.
        "charset_normalizer",
        "idna",
        "certifi",

        "routes.auth",  # Shared auth decorator (require_local_or_token)
        "routes.chatbot_routes",  # Chatbot routes module
        "routes.kids_media_routes",  # Kids media generation routes
        # main.py is NOT a cx_Freeze entry point — it ships as source and is
        # exec'd by app.py:_import_main_app(), so nothing it imports is traced.
        # Listing a sibling like routes.auth does NOT pull these in; each
        # module needs its own entry.  Guarded by
        # tests/test_freeze_packages_complete.py::
        # test_main_py_first_party_imports_are_bundled.
        "routes.spa_fallback",  # 404-vs-SPA decision (#618).  Module-scope
                        # import in main.py, so its absence killed the WHOLE
                        # Flask app: 2026-08-04 23:43:14 gui_app.log
                        # "ModuleNotFoundError: No module named
                        # 'routes.spa_fallback' / Continuing with lightweight
                        # gui_app" — the boot stub then answered every request
                        # with 503 "Nunba is waking up..." and the SPA showed
                        # "Something's off on our end."
        "routes.kids_game_recommendation",  # main.py:4441, imported inside
                        # try/except Exception — the same ModuleNotFoundError
                        # was swallowed into a debug line, so this blueprint
                        # silently never registered in ANY frozen build.
        "routes.db_routes",  # main.py:_register_nunba_consumer_routes, inside
                        # try/except.  It reached the bundle only because
                        # routes.upload_routes imported it for the PDF
                        # pipeline; that pipeline moved to HARTOS (2026-09-13),
                        # and without this entry every frozen build would
                        # silently lose /create_action, /conversation and the
                        # prompt routes.

        # core / integrations / security are HARTOS packages.  They are
        # NOT listed here on purpose — see the matching excludes[] entry
        # below for the SRP rationale.  TL;DR: they're bundled at the
        # install ROOT via include_files (lines ~709-730) for the main
        # exe, AND in python-embed/Lib/site-packages/ for subprocesses.
        # cx_Freeze must NOT also produce a partial copy in lib/ — that
        # third location is the shadow that has caused four production
        # outages (2026-04-21, -24, -25, -26).  See excludes[] below.
        # Gate 6 accounting for HARTOS subpackages added later, e.g.
        # integrations.commerce + integrations.ap2 (McGroce agentic commerce,
        # 2026-09-27): they ride in with the whole integrations/ tree through
        # _hartos_packages (include_files) and the python-embed pip install,
        # so they are deliberately NOT listed here either.

        "uvicorn",
        # Hypercorn + its h11/h2/wsproto/priority dep chain.  Listed
        # explicitly because cx_Freeze's tracer often misses
        # dynamically-imported worker classes (asyncio worker etc.).
        # All five packages are pure-Python wheels (no native compile),
        # safe to bundle on every platform.
        "hypercorn",
        "wsproto",
        "h11",
        "h2",
        "hpack",
        "hyperframe",
        "priority",
        "fastapi",
        "pydantic",
        "sqlalchemy",
        # "crossbarhttp",  # Excluded: circular import issue with cx_Freeze
        "pytz",
        "autobahn",
        "shapely",
        "starlette",
        "alembic",
        "greenlet",
        "importlib.util",
        "urllib.request",
        "urllib.error",
        "zipfile",
        "platform",
        "typing",
        "socket",
        "llama.llama_installer",  # Llama.cpp installer module
        "llama.llama_config",  # Llama.cpp configuration module
        "llama.llama_health_endpoint",  # Llama health endpoint wrapper
        "desktop.tray_handler",  # Cross-platform tray handler
        "desktop.platform_utils",  # Platform utilities
        "desktop.clipboard_monitor",  # Chat bar paste; imported inside app.py's __main__ and a main.py route
        "tts.piper_tts",  # Piper TTS for CPU text-to-speech
        "tts.package_installer",  # Runtime TTS package installer
        "tts.backend_venv",  # Per-backend venv infra (Track A)
        # Imported inside function bodies (package_installer, _torch_probe),
        # which the tracer cannot follow: the "is this D: site private to this
        # user" check before anything there is loaded or installed.
        "tts._private_dir",
        # tts.indic_parler_worker DELETED — was a duplicate __main__ path
        # paralleling HARTOS integrations/service_tools/indic_parler_tool.
        # The central dispatcher (gpu_worker._dispatch_and_run) now spawns
        # the HARTOS tool directly under the engine's venv via
        # ToolWorker(python_exe=...).  See task #53.
        "tts.tts_engine",  # Unified TTS engine (auto-selects GPU/CPU backend)
        "tts.tts_handshake",  # First-run voice-check handshake (gates Ready banner)
        "tts.verified_synth",  # Verified-signal gate (consumed by tts_handshake + _bg_install)
        # The remaining tts.verified_* siblings are deferred-imported from
        # route bodies / app.py runtime probes (`from tts.verified_llm
        # import verify_llm`).  cx_Freeze's static tracer cannot follow
        # function-local imports of submodules whose siblings are already
        # in the tree — Gate 6 (feedback_frozen_build_pitfalls.md Rule 6)
        # demands every runtime-imported module be declared explicitly
        # OR the installed .exe will ModuleNotFoundError on first call.
        # Pulled in 2026-04-22 after reviewer + architect both flagged
        # the omission against 9866b9a..c4f146fc.
        "tts.verified_llm",
        "tts.verified_stt",
        "tts.verified_vlm",
        "tts.verified_audio_gen",
        "tts.verified_video_gen",
        "desktop.ai_installer",  # Unified AI components installer
        "desktop.ai_key_vault",  # Encrypted API key vault
        "desktop.crash_reporter",  # Sentry crash reporting (auto-initialized)
        "desktop.config",  # App configuration (DSN, version, etc.)
        "desktop.indicator_window",  # LLM control indicator
        "desktop.tray_handler",  # System tray handler
        "desktop.platform_utils",  # Platform utilities
        "desktop.glass",  # The ONE floating-window glass module (ribbon
                          # panel + companion both ask it).  Imported at
                          # module level by desktop.indicator_window AND
                          # function-local inside app.py's
                          # _on_companion_loaded — the tracer misses the
                          # second the same way it misses chat_sync, and a
                          # miss here is a ModuleNotFoundError on the first
                          # boot of the installed .exe.
        "desktop.win32_com",  # The one COM vtable helper (DirectComposition
                          # in desktop.glass, ITaskbarList in
                          # desktop.platform_utils).  desktop.glass imports
                          # it at module level, so the tracer reaches it
                          # through the entry above; listed on its own so
                          # that path is not the only thing keeping it in.
        "desktop.companion_surface",  # What the floating companion IS.
                          # MEASURED 2026-09-22: the 11:39 install carried
                          # lib/desktop/companion_surface.pyc with no entry
                          # here, i.e. the tracer followed app.py's
                          # function-local import of it.  Listed anyway, the
                          # same belt-and-braces as desktop.glass above.
        "desktop.main_page_presence",  # The floating companion's gate:
                          # imported in main() before the main window is
                          # created, so a miss would stop the app, not
                          # just the companion (review of c8968c3b).
        "desktop.companion_open_ask",  # The companion's Open on an agent's
                          # question (design_1125 A): a function-local
                          # import in app.py, which the tracer misses.
        "desktop.torch_check",  # Lets a start skip the torch test its files
                          # already passed (#318): a function-local import
                          # in app.py, which the tracer misses.  A miss
                          # here would test at every start, as before.
        "desktop.boot_record",  # One durable line per boot decision.  Every
                          # import of it is function-local (inside app.py's
                          # companion block, on BOTH the success and the
                          # failure path), so the tracer misses it exactly as
                          # it misses desktop.glass above.  A miss here is
                          # worse than usual: this module exists BECAUSE the
                          # companion's failure reason was unreadable, so a
                          # ModuleNotFoundError would silently restore the
                          # very blindness it was written to end.
        "desktop.splash_effects",  # Splash screen effects
        "desktop.media_classification",  # Media classification
        "desktop.guest_identity",  # Hardware-derived stable guest_id (J201)
        "desktop.chat_settings",  # Admin-controlled restore policy/scope (J207)
        "desktop.chat_sync",  # Cross-device chat-history sync (function-local
                              # import in main.py:1079/1102/1127 — tracer misses)
        "desktop.file_sync",  # U9: WhatsApp-style cross-device attachments.
                              # Imported function-local in main.py /api/chat-sync/files/*
                              # handlers; tracer misses the same way chat_sync does.
        "desktop.memory_sync",  # U10: agent memory-graph cross-device replication.
                              # Function-local import in main.py /api/memory-sync/*.
        "wamp_router",  # Embedded WAMP/Crossbar router. Imported via
                        # optional_import in main.py:2585 + statically at
                        # 3298, 4813.  include_files copies the .py via the
                        # root-glob, but cx_Freeze must trace the autobahn /
                        # asyncio dep chain — only the explicit packages[]
                        # entry guarantees that.  Without it, port 8088 never
                        # listens (witnessed 2026-04-21 in gui_app.log:
                        # "ConnectionRefusedError [WinError 1225]" backoff
                        # loop to 264s with no router process).
        "routes.hartos_backend_adapter",  # Backend adapter (single-file module)
        "numpy",
        "jose",  # python-jose — JWT handling (HARTOS social auth)
        # hevolve-database SQL package (pip-installed, full tree for cx_Freeze)
        "sql",
        "sql.crud",
        "sql.models",
        "sql.database",
        "sql.schemas",
        "sql.otp",
        "sql.bookparsing",
        # HARTOS runtime deps (top-level imports in helper.py / hart_intelligence)
        "aiohttp",
        # The WHOLE protobuf package, not the part the tracer follows.  lib/
        # is ahead of python-embed on Nunba.exe's sys.path (app.py inserts
        # lib/ at the front and APPENDS python-embed's site-packages), so the
        # traced subset here shadows python-embed's complete protobuf.  That
        # subset has no timestamp_pb2, and livekit (HARTOS's calls: room
        # tokens, the agent's voice in a call) imports it: measured 2026-10-08
        # on the installed build with Nunba.exe's path order, `from livekit
        # import api, rtc` raised "cannot import name 'timestamp_pb2' from
        # 'google.protobuf' (...\Nunba\lib\google\protobuf\__init__.pyc)".
        # With a complete protobuf there, the same import, the FFI load and a
        # token signature passed (review of Nunba 15139f15).
        "google.protobuf",
        "dotenv",
        "cryptography",
        "redis",
        "bs4",

        # torch._dynamo / torch.fx.experimental.symbolic_shapes import sympy
        # at module-load time.  cx_Freeze's tracer can't follow torch (it's
        # in excludes[] — too heavy for the main bundle) but Indic Parler's
        # gpu_worker subprocess imports sympy through torch.  Listing sympy
        # here is defensive per Gate 6 (feedback_frozen_build_pitfalls.md
        # Rule 1): any runtime-discovered module must be declared.  The
        # real install target for sympy is python-embed/Lib/site-packages/
        # (see EMBED_DEPS in scripts/deps.py).  Nunba.exe itself resolves
        # lib/ FIRST and python-embed last (app.py appends it), so a copy
        # here is the one the main exe imports.
        "sympy",
        # ddgs (the keyless web search, HARTOS hartos/helper.py tier A) finds
        # its engines at run time: ddgs/engines/__init__.py walks the
        # package with pkgutil.iter_modules + importlib.import_module, which
        # the tracer cannot follow.  Traced only, lib/ddgs/engines/ held
        # __init__.pyc and no engine, so in Nunba.exe ENGINES was empty and
        # every search raised KeyError 'text' (measured on build 75, 16 Nov
        # 2026: every research turn came back with no results while yahoo
        # alone, from python-embed's full copy, returned 3 rows).
        "ddgs",
    ],
    "zip_includes": [],
    "build_exe": "build/Nunba",
    "excludes": [
        # ── HARTOS packages: SRP single-source-of-truth ─────────────
        # core / integrations / security live at the install ROOT (via
        # include_files at ~line 709-730) for the main exe runtime, AND
        # in python-embed/Lib/site-packages/ for subprocess runtime.
        # Those are TWO legitimate locations — different runtime
        # contexts (cx_Freeze exe vs python-embed subprocess).
        #
        # cx_Freeze's static import tracer wants to ALSO bundle these
        # into lib/<pkg>/.  That third copy is a parallel path: lib/
        # sits earlier on sys.path than the install-root for the main
        # exe, so a partial lib/<pkg>/ shadows the canonical full copy
        # and the .exe crashes with ModuleNotFoundError on any
        # function-local `from core.X import Y` the tracer missed.
        #
        # Every prior shadow incident (2026-04-21 dev .venv, -24
        # bundle's own lib stripped, -25 stale user site-packages, -26
        # partial lib/core/) was a different VARIANT of this same
        # parallel-path failure.  Each was patched by adding sys.path-
        # scrubbing logic in app.py — symptomatic, not root-cause.
        # Excluding here is the SRP fix: cx_Freeze stops trying to be
        # the bundler for HARTOS code, leaving include_files (top-
        # level) and pip install (python-embed) as the only two paths.
        "core", "core.*",
        "integrations", "integrations.*",
        "security", "security.*",
        # agent_ledger / hevolveai / hevolve_database are also HARTOS-
        # adjacent packages bundled via include_files / python-embed,
        # not lib/.  Same SRP principle.
        "agent_ledger", "agent_ledger.*",
        "hevolve_database", "hevolve_database.*",
        # "unittest" was excluded here for years and every build still
        # shipped it: build/Nunba/lib was reused across builds and carried
        # lib/unittest from before the exclude existed.  The first genuinely
        # fresh lib/ (2026-08-21, after the staging-dir sweep) honoured the
        # exclude — and torch 2.10 CANNOT import without unittest:
        #   torch/__init__ -> torch.nested -> torch.fx ->
        #   torch/utils/_config_module.py:10  `import unittest`
        #   -> ModuleNotFoundError -> 392 poisoned torch.* stay in
        #   sys.modules -> every later import dies with "partially
        #   initialized module 'torch' has no attribute 'autograd'"
        #   -> Tier-3.  Restoring unittest alone flipped the same tree to
        #   Tier-1 (validate 62/0/0, 2026-08-21T19:17).
        # unittest is therefore in packages[] below (forced include — the
        # tracer can't see torch's import, torch lives in python-embed).
        # "test"/"tests" stay excluded; they are the CPython test suite.
        "test", "tests",
        "shapely.plotting", "shapely.tests",
        # Exclude large unnecessary packages
        "cv2", "opencv",  # pyautogui uses PIL.ImageGrab on Windows, not cv2
        "torch", "torchvision", "torchaudio", "tensorflow", "keras",
        # embodied_ai/hevolveai are pip-installed but their heavy deps
        # (torch, transformers) are bundled via python-embed, not cx_Freeze
        "embodied_ai", "hevolveai",
        "matplotlib", "scipy", "numpy.tests",
        # wandb is pulled transitively by autogen → flaml; never used
        # at runtime and adds ~60MB of .exe + proto files to the build.
        "wandb", "wandb_core",
        # Heavy transitive deps not used at runtime (~200MB total):
        # pandas: 37M (only chromadb.utils.results optional formatting)
        # sklearn: 30M (only HevolveAI latent_transfer, excluded above)
        # NOTE: onnxruntime was excluded here as "36M transitive via
        # langchain" — but it is NOT unused: the bundled Piper TTS needs it
        # for inference, so it is force-included in packages[] above (see
        # that note for the full failure mode). Do NOT re-add it here.
        # faiss: 24M + faiss_cpu: 50M libs (transitive, chromadb optional)
        # kubernetes: 18M (chromadb distributed mode, not enabled)
        # grpc: 12M (chromadb/OpenTelemetry optional)
        # lief: 12M (binary analysis, unknown transitive)
        # bitsandbytes: 166M (HevolveAI optional GPU accelerator)
        # NOTE: sympy was previously excluded but is load-bearing via
        # torch._dynamo → torch.utils._sympy → sympy at import time for
        # Indic Parler / any transformers TTS worker.  It now lives in
        # python-embed (EMBED_DEPS) and packages[] above.
        "pandas", "pandas.tests",
        "sklearn", "sklearn.tests",
        "faiss", "faiss_cpu",
        "kubernetes",
        "grpc", "grpcio",
        "lief",
        "bitsandbytes",
        "posthog",  # analytics (chromadb optional)
        "IPython", "jupyter", "notebook",
        "pandas.tests", "PIL.tests",
        "setuptools", "distutils",
        "lib2to3", "email.test",
        # Exclude test suites
        "asyncio.test", "ctypes.test",
        "tkinter.test", "sqlite3.test",
        # Documentation
        "pydoc_data",
        # Exclude Qt (using EdgeChromium/WebView2 instead)
        "PyQt5", "PyQt6", "PySide2", "PySide6", "qtpy",
        "webview.platforms.qt",
        # pycparser is included as source files in lib_src to avoid circular import
        "pycparser",
        # `agents` is the openai-agents SDK, an OPTIONAL transitive of
        # sentry_sdk.integrations.openai_agents.patches.error_tracing.
        # Sentry guards the imports with try/except, but cx_Freeze's
        # static tracer reports the missing modules as validation errors
        # ("Fix import errors above before distributing"), failing the
        # macOS Build Nunba step. We don't ship openai-agents, so exclude.
        "agents", "agents.*",
        # Linux-only agent_engine modules (WebKit2/GTK, Conky, PipeWire)
        "integrations.agent_engine.liquid_ui_service",
        "integrations.agent_engine.shell_manifest",
        "integrations.agent_engine.theme_service",
        "integrations.agent_engine.model_bus_service",
        "integrations.agent_engine.compute_mesh_service",
        "integrations.agent_engine.app_bridge_service",
    ],
    # Extract pythonnet packages from zip to avoid import issues
    "zip_exclude_packages": [
        "pythonnet", "clr_loader", "cffi",
        # onnxruntime ships a C-extension (onnxruntime_pybind11_state.pyd)
        # plus capi/*.dll — Windows cannot load a .pyd or its dependent
        # DLLs from inside library.zip, so the package must stay unzipped
        # in lib/onnxruntime/.  Pairs with the packages[] force-include
        # above; without both, Piper TTS synth fails at import time.
        "onnxruntime",
        # NOTE: langchain_core was briefly listed here as a workaround
        # for the frozen-binary LanguageModelOutput import failure (run
        # 707bc75f).  Reverted in favour of the real fix: lazy-import
        # langchain_classic.{schema,utilities,memory} inside the
        # helper.py functions that actually use them (HARTOS commit
        # 5d507a9-followup).  Without the module-top import, helper +
        # reuse_recipe + gather_agentdetails + create_recipe no longer
        # trigger the broken langchain_core.language_models __getattr__
        # chain at frozen-binary import time, so cx_Freeze's bundle
        # works as-is.  Same rule the rest of HARTOS already follows
        # for torch/transformers (heavy / lazy-init-prone deps).
    ],
    # ── Auto-discover source files instead of manual listing ──
    # All .py files in project root (except app.py which is the entry point,
    # build/test scripts, and venv dirs)
    "include_files": (
        # 1. Auto-include the git-tracked .py files from project root
        # These are needed because app.py loads main.py via importlib (not standard import)
        # and cx_Freeze doesn't trace importlib.util.spec_from_file_location targets.
        # (untracked scratch scripts at the root shipped, 2026-10-21)
        [(f, f) for f in tracked_files(glob.glob("*.py"))
         if f not in ("app.py", "setup.py") and not f.startswith(("test_", "_test_"))]
        # 2. Auto-include ALL .json files from project root (config, templates)
        + [(f, f) for f in glob.glob("*.json")]
        # 3. Auto-include ALL .png/.ico asset files from project root
        + [(f, f) for f in glob.glob("*.png") + glob.glob("*.ico")]
        # 4. License (origin attestation requires it)
        + ([("LICENSE", "LICENSE")] if os.path.isfile("LICENSE") else [])
        # 5. Key directories
        + [
            ("templates", "templates"),
            ("landing-page/build", "landing-page/build"),
        ]
        # 5. Assets directory (bundled fonts, etc.) if it exists
        + ([("assets", "assets")] if os.path.isdir("assets") else [])
        # 6. autobahn nvx .c source files (read at import time by CFFI builder)
        + ([(f, os.path.join("lib", "autobahn", "nvx", os.path.basename(f)))
            for f in glob.glob(os.path.join(
                os.path.dirname(__import__('autobahn').__file__), 'nvx', '*.c'))]
           if __import__('importlib').util.find_spec('autobahn') else [])
    ),
    "includes": [
        "numpy.core._multiarray_umath",
        "numpy.core._multiarray_tests",
        "numpy.linalg.lapack_lite",
        "numpy.random._common",
        "numpy.random._generator",
        "numpy.random._mt19937",
        "numpy.random._pcg64",
        "numpy.random._philox",
        "numpy.random._sfc64",
        # pywebview platform backends — must be explicit; cx_Freeze can't trace dynamic loading
        "webview.platforms.edgechromium",
        "webview.platforms.winforms",
        # ── hartos submodules cx_Freeze cannot trace ──
        # The hartos package ships TWICE: complete, as an include_files copy at
        # <root>/hartos/, and again as whatever cx_Freeze's static tracing found,
        # at lib/hartos/.  lib/ is FIRST on sys.path in a frozen app, so the
        # traced subset SHADOWS the complete copy.  Anything tracing missed is
        # then unreachable at runtime even though the .py sits right there.
        #
        # Measured on the installed 2026-08-31 build (BUILD_SHA=677f544e): source
        # hartos/ had 21 modules, lib/hartos/ had 14.  hartos.lifecycle_hooks
        # imported fine (its .pyc was in lib/); hartos.hartos_bootstrap raised
        # "No module named 'hartos.hartos_bootstrap'" on all 6 retries, on EVERY
        # boot, because main.py imports it lazily INSIDE _start_hartos_bootstrap
        # so tracing never saw it.  Consequence: bootstrap() never ran, so
        # register_all_blueprints never ran, so the desktop had ZERO HARTOS
        # blueprints — empty dashboard, empty agent_engine, and /api/claude/v1
        # 404 on :5000, which silently disables the Claude Code EXPERT tier on
        # every install.  Same shadowing class as the `desktop` namesake bug.
        #
        # run_debug and hart_cli are deliberately NOT here: both are dev-only
        # entry points, and run_debug imports hart_intelligence_entry at module
        # level, which would drag the whole app into cx_Freeze's trace (the same
        # RecursionError risk that excludes hevolveai above).  The post-build
        # gate below knows they are exempt.
        "hartos.hartos_bootstrap",
        "hartos.crossbar_server",
        "hartos.hartos_speech",
        "hartos.hartos_speech_stitch",
        # Imported lazily inside hartos.ai_key_vault.reads_from_env (the env
        # names a vault value may be delivered to), so tracing never sees it.
        "hartos.env_secrets_manifest",
    ],
    "include_msvcr": True,
    "bin_includes": ["zlib.dll"],
    "bin_path_includes": ["zlib"]
}

if zlib_path:
    build_exe_options["include_files"].append((zlib_path, "zlib.dll"))

# Include pycparser source files to avoid circular import issues in frozen app
# The source .py files handle circular imports correctly, unlike compiled .pyc
# Copy to lib_src/pycparser so we can add lib_src to sys.path
if pycparser_source:
    build_exe_options["include_files"].append((pycparser_source, "lib_src/pycparser"))
    print("Including pycparser source files for proper import handling")

build_exe_options["include_files"] = [item for item in build_exe_options["include_files"] if item is not None]

# Include *.libs DLL directories (numpy.libs, shapely.libs, etc.)
# cx_Freeze traces Python modules but NOT these companion DLL directories.
# Without them, .pyd extensions fail at runtime (e.g. numpy can't find libopenblas).
import site as _site

_site_packages_dirs = _site.getsitepackages() if hasattr(_site, 'getsitepackages') else []
# Also check the venv site-packages directly
_venv_sp = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), 'Lib', 'site-packages')
if os.path.isdir(_venv_sp) and _venv_sp not in _site_packages_dirs:
    _site_packages_dirs.append(_venv_sp)

for _sp_dir in _site_packages_dirs:
    if not os.path.isdir(_sp_dir):
        continue
    for _entry in os.listdir(_sp_dir):
        if _entry.endswith('.libs'):
            _libs_src = os.path.join(_sp_dir, _entry)
            if os.path.isdir(_libs_src):
                # Bundle into lib/<name>.libs so app.py's DLL path fix finds them
                build_exe_options["include_files"].append((_libs_src, f"lib/{_entry}"))
                print(f"Including DLL directory: {_entry}")

# python-embed .libs DLLs (sklearn, scipy etc.) are handled by the
# post-build copytree step — see below setup() call.

# Conditionally include optional packages that may not be installed
import importlib.util as _ilu

_optional_packages = [
    "autogen",            # pyautogen 0.2.x (import autogen)
    "autogen_agentchat",  # autogen-agentchat 0.4+ (import autogen_agentchat)
    "apscheduler",
    "json_repair",
    # hart-backend packages — these are bundled via include_files from
    # sibling HARTOS directory (lines below). Do NOT list integrations.*,
    # security, or core here — they're namespace packages in wheel installs
    # which crash cx_Freeze's include_package(). cx_Freeze picks them up
    # from include_files instead.
    *[p for p in ["agent_ledger"]
      if _ilu.find_spec(p) and getattr(_ilu.find_spec(p), 'origin', None)],
    # HevolveAI (Embodied Continual Learner) — excluded from cx_Freeze tracing
    # to avoid RecursionError from torch/transformers dependency chain.
    # Bundled via python-embed shutil.copytree in post-build step.
    # "hevolveai",
    # "embodied_ai",
    # Cloud LLM provider SDKs (installed if user selects that provider in wizard)
    "langchain_anthropic",
    "langchain_google_genai",
    "langchain_groq",
    # LangChain extras — langchain_classic and langchain_core are mandatory (in packages above)
    "langchain",
    "langchain_community",
    "langchain_openai",
    # Encrypted vault dependencies
    "cryptography",
    # Crash reporting
    "sentry_sdk",
    # chardet 7 is mypyc-compiled: its orchestrator .pyd imports
    # chardet.pipeline.binary and .bom, plain modules cx_Freeze cannot see
    # from inside a .pyd, so the traced copy in lib/ had 13 of the 15
    # pipeline modules.  lib/ is first on the path, so that partial copy won
    # over the full one beside it and crawl4ai never imported (installed
    # build #49, 2026-12-14 09:13 IST: "No module named
    # 'chardet.pipeline.binary'"; every page read fell to the plain reader).
    # Listed here, the whole package is copied, as ddgs is.
    "chardet",
    # rich, the next miss behind chardet: crawl4ai imports rich.layout from
    # a place the tracer did not follow, so the traced copy in lib/ had 74
    # of rich's 100 modules and no layout, ahead of the full copy on the
    # path (installed build #52, 2026-12-15 09:54 IST: "No module named
    # 'rich.layout'"; every page read still fell to the plain reader).
    # Listed here, the whole package is copied.  It is the build venv's
    # rich (14.x, requirements-lock.txt); crawl4ai asks for rich>=13.9.4.
    "rich",
    # Google auth (Hevolve_Database JWT + OAuth)
    "google.auth",
    "google.oauth2",
]
for _pkg in _optional_packages:
    if _ilu.find_spec(_pkg):
        build_exe_options["packages"].append(_pkg)
        print(f"Including optional package: {_pkg}")
    else:
        print(f"Optional package not found, skipping: {_pkg}")

# Include hart-backend root modules from pip-installed location or local clone
def find_hevolve_modules():
    """Find hart-backend root .py modules from pip install or local source.

    Checks ALL sources and merges results — never early-returns so that
    modules missing from pip (e.g. cultural_wisdom) get picked up from
    the sibling directory.
    """
    # Auto-discover from HARTOS pyproject.toml — single source of truth.
    # Uses regex (not tomllib) to avoid cx_Freeze import-tracing recursion.
    # Try sibling path first (developer + CI-with-symlink), then the CI
    # _deps/ fallback (when the symlink creation failed).
    hevolve_modules = None
    _hartos_toml_candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     '..', '..', 'HARTOS', 'pyproject.toml'),
        os.path.join('_deps', 'HARTOS', 'pyproject.toml'),
    ]
    _hartos_toml = next((p for p in _hartos_toml_candidates if os.path.isfile(p)), None)
    if _hartos_toml:
        import re
        try:
            with open(_hartos_toml, encoding='utf-8') as _tf:
                _toml_text = _tf.read()
            # Extract py-modules list: everything between py-modules = [ ... ]
            _match = re.search(r'py-modules\s*=\s*\[(.*?)\]', _toml_text, re.DOTALL)
            if _match:
                _raw = _match.group(1)
                hevolve_modules = re.findall(r'"(\w+)"', _raw)
                _skip = {'setup', 'embedded_main', 'hart_cli'}
                hevolve_modules = [m for m in hevolve_modules if m not in _skip]
                print(f"Auto-discovered {len(hevolve_modules)} HARTOS modules from pyproject.toml")
        except Exception as _te:
            print(f"WARNING: Failed to parse HARTOS pyproject.toml: {_te}")

    if not hevolve_modules:
        # Fallback: hardcoded list (keep in sync with HARTOS pyproject.toml py-modules)
        hevolve_modules = [
            # Entry/facade surface only — the implementation modules live in
            # the hartos/ package since 2026-08-30 and ship whole via
            # _hartos_packages below, not as flat top-level modules.
            'hart_intelligence', 'hart_intelligence_entry',
            'embedded_main', 'hart_version', 'asgi',
        ]
    found = {}  # mod_name -> (src_path, dst_name)

    # Same source order as _hartos_packages below: the sibling checkout
    # first, so lib/'s root modules and <root>/<package>/ come from ONE
    # tree.  The hartos_backend_src clone comes LAST: build.py makes it
    # from the fixed HEVOLVE_BRANCH and it can be months behind.  Measured
    # 2026-09-15 (build 1001): pip's lookup found nothing mid-build, the
    # clone (gpt4.1 at 3e9d4d2, 2026-04-23) won, and lib/ froze an April
    # hart_intelligence_entry under a current python-embed.

    # 1. sibling HARTOS directory (developer + CI-with-symlink) or
    #    CI _deps/HARTOS fallback (when the symlink failed).
    _hartos_root_candidates = [
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     '..', '..', 'HARTOS'),
        os.path.join('_deps', 'HARTOS'),
    ]
    for llm_dir in _hartos_root_candidates:
        if not os.path.isdir(llm_dir):
            continue
        for mod_name in hevolve_modules:
            if mod_name in found:
                continue
            mod_path = os.path.join(llm_dir, f"{mod_name}.py")
            if os.path.isfile(mod_path):
                # Place in lib/ (compiled by cx_Freeze), not root (raw .py)
                found[mod_name] = (mod_path, os.path.join("lib", f"{mod_name}.py"))

    # 2. pip-installed modules
    import importlib.util
    for mod_name in hevolve_modules:
        if mod_name in found:
            continue
        spec = importlib.util.find_spec(mod_name)
        if spec and spec.origin and os.path.isfile(spec.origin):
            found[mod_name] = (spec.origin, os.path.join("lib", f"{mod_name}.py"))

    # 3. local clone in hartos_backend_src/ (stale by construction; last resort)
    src_dir = 'hartos_backend_src'
    if os.path.isdir(src_dir):
        for mod_name in hevolve_modules:
            if mod_name in found:
                continue
            mod_path = os.path.join(src_dir, f"{mod_name}.py")
            if os.path.isfile(mod_path):
                found[mod_name] = (mod_path, os.path.join("lib", f"{mod_name}.py"))

    # Report
    missing = [m for m in hevolve_modules if m not in found]
    print(f"Found {len(found)}/{len(hevolve_modules)} hart-backend modules")
    for mod_name, (src, _) in found.items():
        print(f"  {mod_name} <- {src}")
    if missing:
        print(f"  MISSING: {', '.join(missing)}")

    return list(found.values())

hevolve_files = find_hevolve_modules()
build_exe_options["include_files"].extend(hevolve_files)

# Always include agent_ledger from sibling dir (namespace package issue).
# agent_ledger is core to distributed coordination (TaskLedger UI,
# DistributedTaskCoordinator, LedgerPubSub delegation broadcasts) and
# is consumed by HARTOS itself (create_recipe, lifecycle_hooks,
# integrations/agent_engine/api.py) plus Nunba tts_engine.  Shipping a
# build without it produces a runtime ImportError that the admin UI
# surfaces as 501 from /api/agent-engine/ledger/tasks → "No tasks
# found" with no diagnostic trail.  Treat missing source as a hard
# build-abort, not a warning.
_agent_ledger_candidates = [
    # 1. Sibling HARTOS (when developer cloned HARTOS next to Nunba, or
    #    when CI mklink /J to _deps/HARTOS succeeded).
    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                 '..', '..', 'HARTOS', 'agent-ledger-opensource', 'agent_ledger'),
    # 2. Vendored copy inside this repo.
    os.path.join('hartos_backend_src', 'agent_ledger'),
    # 3. CI checkout location.  GitHub Actions checks out HARTOS into
    #    Nunba/_deps/HARTOS and then `mklink /J ../HARTOS _deps/HARTOS`
    #    with `|| true` masking failures.  When the junction creation
    #    fails (observed 2026-05-14 on run 25842004495 build-windows),
    #    the sibling path is empty and the build aborts.  This direct
    #    lookup is the resilient fallback.
    os.path.join('_deps', 'HARTOS', 'agent-ledger-opensource', 'agent_ledger'),
]
_agent_ledger_resolved = None
for _al_path in _agent_ledger_candidates:
    if os.path.isdir(_al_path) and os.path.isfile(os.path.join(_al_path, '__init__.py')):
        build_exe_options["include_files"].append((os.path.normpath(_al_path), "agent_ledger"))
        _agent_ledger_resolved = os.path.normpath(_al_path)
        print(f"Including agent_ledger package <- {_agent_ledger_resolved}")
        break
if _agent_ledger_resolved is None:
    raise RuntimeError(
        "agent_ledger package source not found.  Searched:\n  - "
        + "\n  - ".join(_agent_ledger_candidates)
        + "\nClone HARTOS as a sibling directory or vendor the package "
        "into hartos_backend_src/agent_ledger before building."
    )

# Include HARTOS package directories if not pip-installed (integrations, core, security)
_hartos_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           '..', '..', 'HARTOS')
_hartos_packages = [
    ("integrations", "integrations"),
    ("core", "core"),
    ("security", "security"),
    ("hartos", "hartos"),   # implementation package (root modules moved 2026-08-30)
    # NO ("desktop", ...) here: Nunba owns the top-level desktop package.
    # HARTOS's former 2-file namesake shadowed it (12 import failures,
    # 2026-08-31); its vault now ships inside the hartos package above.
]
# Always include from sibling HARTOS — these are namespace packages when
# pip-installed, so cx_Freeze can't trace them via `packages`. The
# include_files copy is the only reliable way to bundle them.
#
# The `_deps/HARTOS` candidate is the same CI fallback the pyproject lookup and
# the agent_ledger lookup above already have, and it was missing HERE. On the
# Windows runner the `ln -sf ... ../HARTOS || true` step reports success while
# creating nothing, `hartos_backend_src/` is not in the repo, so every CI
# Windows build since the sibling layout was introduced printed four "not
# found" warnings and shipped without this root copy, while Linux and macOS
# shipped it. Measured 2026-09-22 on run 35688418793: build-linux "Including
# core package <- .../HARTOS/core" x4, build-windows "WARNING: core package
# not found" x4, both green.
#
# What that did NOT mean: an installer without its backend. The same four
# packages reach the frozen exe a second way, the pip install of _deps/HARTOS
# into the bundled python-embed, and that build's own --validate passed 62/0
# with the in-process backend available. The real losses were (1) the root
# copy is the fallback for any module cx_Freeze's tracing misses, and (2) the
# lib/hartos shadowing gate further down only runs when the root copy exists,
# so it silently skipped on every CI Windows build and the bug it exists to
# catch could recur there unseen.
#
# Missing is therefore FATAL, not a warning: a Windows build that bundles less
# than Linux and macOS, with its shadowing gate disarmed, is not worth
# shipping, and a red build is the only signal anyone reads. Same treatment
# agent_ledger already gets above.
for _pkg_dir, _pkg_name in _hartos_packages:
    _pkg_candidates = [
        os.path.join(_hartos_dir, _pkg_dir),
        os.path.join('_deps', 'HARTOS', _pkg_dir),
        os.path.join('hartos_backend_src', _pkg_dir),
    ]
    for _candidate in _pkg_candidates:
        if os.path.isdir(_candidate) and os.path.isfile(os.path.join(_candidate, '__init__.py')):
            build_exe_options["include_files"].append((os.path.normpath(_candidate), _pkg_name))
            print(f"Including {_pkg_name} package <- {os.path.normpath(_candidate)}")
            break
    else:
        raise RuntimeError(
            f"HARTOS package '{_pkg_name}' not found; refusing to build an installer "
            f"without it (hart_intelligence_entry imports it at module top).  Searched:\n  - "
            + "\n  - ".join(_pkg_candidates)
            + "\nClone HARTOS as a sibling directory, or make sure the CI sibling "
            "checkout landed in _deps/HARTOS."
        )

# Verify sql package is pip-installed (from hevolve-database canonical repo).
# cx_Freeze traces it automatically when listed in packages above.
try:
    _sql_spec = _ilu.find_spec("sql")
    if _sql_spec:
        print(f"sql package found: {_sql_spec.origin or _sql_spec.submodule_search_locations}")
    else:
        print("WARNING: hevolve-database not pip-installed — run: pip install -e ../Hevolve_Database")
except Exception as _sql_err:
    print(f"WARNING: sql package check failed ({_sql_err}) — continuing anyway")

# Include langchain config.json (tool endpoints, search keys) — needed by hart_intelligence (hart_intelligence_entry.py).
# SECURITY: Bundle as langchain_config.json (NOT config.json) to avoid collision with
# project root config.json AND to prevent accidental inclusion of production API keys.
# The ai_key_vault now handles encrypted API key storage — config.json is only needed
# for non-secret settings like CSE IDs and tool endpoint URLs.
_langchain_config = None
for _cfg_candidate in [
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'HARTOS', 'config.json'),
    os.path.join('hartos_backend_src', 'config.json'),
]:
    if os.path.isfile(_cfg_candidate):
        _langchain_config = os.path.normpath(_cfg_candidate)
        break
if _langchain_config and os.path.isfile(_langchain_config):
    # Double-check file actually exists (path may resolve differently across envs)
    try:
        import json as _json_check
        with open(_langchain_config) as _f:
            _cfg_data = _json_check.load(_f)
        _secret_keys = [k for k in _cfg_data if 'API_KEY' in k.upper() or 'SECRET' in k.upper()]
        if _secret_keys:
            print(f"WARNING: langchain config.json contains secret keys: {_secret_keys}")
            print("         These will be bundled into the exe. Use ai_key_vault for encrypted storage.")
    except Exception:
        pass
    print(f"Including langchain config.json <- {_langchain_config}")
    build_exe_options["include_files"].append((_langchain_config, "langchain_config.json"))
    _openapi_yaml = os.path.join(os.path.dirname(_langchain_config), 'openapi.yaml')
    if os.path.isfile(_openapi_yaml):
        build_exe_options["include_files"].append((os.path.normpath(_openapi_yaml), "openapi.yaml"))
        print(f"Including openapi.yaml <- {_openapi_yaml}")
else:
    # Create a minimal config.json so hart_intelligence (hart_intelligence_entry.py) doesn't crash
    import json as _json_min
    _min_config = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'langchain_config.json')
    if not os.path.isfile(_min_config):
        with open(_min_config, 'w') as _f:
            _json_min.dump({"OPENAI_API_KEY": "", "GOOGLE_CSE_ID": ""}, _f)
    build_exe_options["include_files"].append((os.path.normpath(_min_config), "langchain_config.json"))
    print("NOTE: langchain config.json not found — created minimal placeholder")

def get_directory_hash(directory):
    """SHA-256 hash of entire directory tree: every dir name, file name, and byte of content."""
    import hashlib
    hash_obj = hashlib.sha256()
    for root, dirs, files in os.walk(directory):
        dirs.sort()  # deterministic walk order
        rel_root = os.path.relpath(root, directory)
        # Hash directory names so empty/missing dirs change the hash
        for d in dirs:
            hash_obj.update(os.path.join(rel_root, d).encode('utf-8'))
        # Hash each file's relative path + full content
        for name in sorted(files):
            filepath = os.path.join(root, name)
            rel_path = os.path.join(rel_root, name)
            hash_obj.update(rel_path.encode('utf-8'))
            try:
                with open(filepath, 'rb') as f:
                    while True:
                        data = f.read(65536)
                        if not data:
                            break
                        hash_obj.update(data)
            except OSError:
                pass
    return hash_obj.hexdigest()

# ── Source python-embed integrity scan ─────────────────────────────
# Witnessed regression (2026-04-27): a prior pip install --target into
# python-embed/Lib/site-packages got interrupted (Ctrl-C / OOM /
# antivirus quarantine), leaving transformers/.../t3.py written with
# NULL bytes in the middle.  The .py was a stable hash from then on,
# so SHA-based skip-copy below kept saying "source unchanged, skipping
# copy" forever — the corruption persisted across every rebuild and
# every Nunba installer shipped the same broken file.  Users hit
# `SyntaxError: source code string cannot contain null bytes` on
# `from transformers import ...` for weeks.
#
# Fix: validate the SOURCE python-embed BEFORE the hash check.  Same
# checks as the post-build validator (METADATA Name: header, .py null
# bytes), applied to the SOURCE so corruption is caught before it gets
# hashed-as-canonical.  Failing here also short-circuits the
# skip-copy logic — operator must fix the source before any further
# build can succeed.
def _validate_python_embed_source() -> list[tuple[str, str]]:
    """Scan source python-embed/Lib/site-packages for known
    corruption patterns the cx_Freeze copy would propagate.
    Returns [(path, reason), ...] for every bad file found."""
    bad: list[tuple[str, str]] = []
    sp = os.path.join("python-embed", "Lib", "site-packages")
    if not os.path.isdir(sp):
        return bad
    # Pass 1: dist-info METADATA must have a `Name:` header before
    # the body delimiter (matches what packages_distributions reads).
    for entry in os.listdir(sp):
        full = os.path.join(sp, entry)
        if not (os.path.isdir(full) and entry.endswith('.dist-info')):
            continue
        meta = os.path.join(full, 'METADATA')
        # os.path.isfile() SWALLOWS OSError and returns False, so an
        # ERROR_ACCESS_DENIED read as "METADATA file missing" -- and the
        # repair recipe printed below then prescribed rm -rf, which hits
        # the very same denial.  That chain is what turned an elevated
        # build's ACL damage into "23 file(s) STILL corrupt" for hours
        # (2026-08-14).  Probe with os.stat() so absence and denial stay
        # distinguishable.  Guarded by tests/test_build_script.py.
        try:
            os.stat(meta)
        except FileNotFoundError:
            bad.append((full, 'METADATA file missing'))
            continue
        except OSError as exc:
            bad.append((meta, f'unreadable ({exc.strerror}) — a PERMISSION '
                              f'failure, not corruption'))
            continue
        try:
            with open(meta, encoding='utf-8', errors='replace') as fh:
                has_name = False
                for line in fh:
                    if line.startswith('Name:'):
                        has_name = True
                        break
                    if line.strip() == '':
                        break
            if not has_name:
                bad.append((meta, 'no Name: header in METADATA'))
        except OSError as exc:
            bad.append((meta, f'read error: {exc}'))
    # Pass 2: .py files with NULL bytes (reproduces the cycle-7
    # transformers/.../t3.py SyntaxError).  Only the first 64 KB of
    # each file is scanned — a NULL anywhere in the parsed prefix is
    # enough to break Python's compiler.  Capping the read keeps the
    # scan O(N_files × 64KB) instead of O(total_python_embed_bytes)
    # which would be minutes on a hot site-packages.
    for root, _dirs, files in os.walk(sp):
        for fn in files:
            if not fn.endswith('.py'):
                continue
            fp = os.path.join(root, fn)
            try:
                with open(fp, 'rb') as fh:
                    chunk = fh.read(64 * 1024)
                if b'\x00' in chunk:
                    bad.append((fp, 'NULL bytes found in .py source'))
            except OSError as exc:
                bad.append((fp, f'read error: {exc}'))
    return bad


def _build_import_to_pip_map(sp: str) -> dict[str, str]:
    """Walk every *.dist-info in `sp`, read METADATA Name: + top_level.txt,
    return {import_name: pip_dist_name}.

    Why this exists: PyPI dist names rarely match Python import names.
    `chatterbox-tts` installs the `chatterbox` package; `resemble-perth`
    installs `perth`; `descript-audio-codec` installs `dac`.  When a
    .py file at `<sp>/<import_name>/...` is corrupt, the autorepair
    needs the PyPI dist name to pip-install — guessing from the dir
    name lands on the wrong (unrelated) package and silently doesn't
    fix the corruption (witnessed: cycle 8 — pip install `chatterbox`
    grabbed an old chatbot framework instead of ResembleAI's
    chatterbox-tts; the corrupt models/t3/t3.py survived and shipped).

    The dist-info itself records the mapping authoritatively:
      * METADATA's `Name:` header is the PyPI dist name
      * top_level.txt lists the import names the package provides
    Inverting top_level.txt → Name: gives us the right pip name for
    every corrupt import path the validator finds.

    Robust against missing top_level.txt (older pip versions / wheel
    packages) by also indexing the dist-info's own derived name.
    Robust against multiple top-levels per dist (e.g. `setuptools`
    provides `setuptools`, `pkg_resources`, `_distutils_hack`)."""
    out: dict[str, str] = {}
    if not os.path.isdir(sp):
        return out
    for entry in os.listdir(sp):
        full = os.path.join(sp, entry)
        if not (os.path.isdir(full) and entry.endswith('.dist-info')):
            continue
        # 1) PyPI dist name from METADATA Name:
        pip_name = ''
        meta = os.path.join(full, 'METADATA')
        if os.path.isfile(meta):
            try:
                with open(meta, encoding='utf-8', errors='replace') as f:
                    for line in f:
                        if line.startswith('Name:'):
                            pip_name = line.split(':', 1)[1].strip()
                            break
                        if line.strip() == '':
                            break
            except OSError:
                pass
        # Fallback: derive from `<name>-<version>.dist-info` dir name
        if not pip_name:
            pip_name = entry[:-len('.dist-info')].rsplit('-', 1)[0]
        # 2) Import names from top_level.txt
        top = os.path.join(full, 'top_level.txt')
        import_names: list[str] = []
        if os.path.isfile(top):
            try:
                with open(top, encoding='utf-8', errors='replace') as f:
                    for line in f:
                        n = line.strip()
                        if n:
                            import_names.append(n)
            except OSError:
                pass
        # If no top_level.txt, fall back to the dist's own derived name
        # normalized (dashes -> underscores) which usually matches
        if not import_names:
            import_names.append(pip_name.replace('-', '_'))
        for n in import_names:
            # First mapping wins (deterministic if multiple dist-infos
            # claim the same top-level).
            out.setdefault(n, pip_name)
    return out


# ── Self-heal corrupt sibling repos in python-embed ──
# python-embed occasionally ends up with zero-filled .py copies of the sibling
# repos (a partial/interrupted write the SHA skip-copy then locks in).  pip
# can't repair them by name (they aren't on PyPI), so the validator
# re-installs them FROM THE LOCAL CLONE with --force-reinstall, overwriting the
# corruption.  Candidate paths mirror build.py's _install_* fns.
def _sibling_repo_candidates(repo_name: str) -> list[str]:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [
        os.path.join(root, '..', repo_name),
        os.path.join(os.path.expanduser('~'), 'PycharmProjects', repo_name),
    ]


# top-level package dirs each sibling repo provides in site-packages
_SIBLING_REPO_PROVIDES = {
    'hevolveai': {'hevolveai', 'embodied_ai'},
    # not crossbarhttp: that is crossbarhttp3's (Hevolve_Database's stub of
    # it is gone, and _ship_the_real_crossbarhttp puts the real one back)
    'Hevolve_Database': {'sql'},
    'HARTOS': {
        'integrations', 'security', 'core', 'agent_ledger',
        'hartos',   # implementation package (flat root modules moved in, 2026-08-30)
        'hart_intelligence', 'hart_intelligence_entry', 'embedded_main',
        'hart_sdk', 'hart_version', 'asgi',
    },
}
# dist-info base name → owning repo (for corrupt *.dist-info dirs)
_SIBLING_DIST_TO_REPO = {
    'hart_backend': 'HARTOS', 'hartos': 'HARTOS', 'agent_ledger': 'HARTOS',
    'hevolveai': 'hevolveai', 'hevolve_database': 'Hevolve_Database',
}


def _owning_sibling_repo(pkg_dir: str):
    """Return the sibling-repo clone name that provides `pkg_dir`, or None."""
    name = pkg_dir
    for _suf in ('.dist-info', '.egg-info'):
        if name.endswith(_suf):
            name = name[: -len(_suf)].rsplit('-', 1)[0]  # strip version
            break
    if name.lower() in _SIBLING_DIST_TO_REPO:
        return _SIBLING_DIST_TO_REPO[name.lower()]
    for _repo, _provides in _SIBLING_REPO_PROVIDES.items():
        if name in _provides:
            return _repo
    return None


def _reinstall_sibling_from_local(repo_name: str) -> bool:
    """Force-reinstall a sibling repo from its local clone into python-embed,
    overwriting any zero-filled corruption.  Returns True on success."""
    import subprocess as _sp
    sp = os.path.join("python-embed", "Lib", "site-packages")
    for path in _sibling_repo_candidates(repo_name):
        if (os.path.exists(os.path.join(path, 'setup.py'))
                or os.path.exists(os.path.join(path, 'pyproject.toml'))):
            print(f"  python-embed: self-heal — re-installing {repo_name} from "
                  f"{os.path.normpath(path)} ...")
            _r = _sp.run(
                [sys.executable, "-m", "pip", "install", "--target", sp,
                 "--upgrade", "--force-reinstall", "--no-deps",
                 "--no-build-isolation", "--quiet", path],
                capture_output=True, text=True, timeout=900,
            )
            if _r.returncode == 0:
                print(f"  python-embed: {repo_name} re-installed OK")
                return True
            # Print the WHOLE error, not [:300].
            #
            # The old 300-char cut landed mid-path on every observed failure
            # ("...File \"C:\\Users\\sathi\\PycharmProjects\\Nunba-HART-Comp")
            # so the actual pip exception was never visible.  Three separate
            # build failures on 2026-08-12 could not be attributed for exactly
            # that reason, while the SAME pip command run by hand succeeded —
            # meaning the cause is specific to the in-build context and lives
            # entirely inside the text we were throwing away.
            #
            # A diagnostic that truncates before the diagnosis is worse than
            # no diagnostic: it looks like information and misdirects.  Same
            # failure shape as the TTS stage that logged nothing on success.
            # Build logs are captured to a file, so length is not a concern
            # here; being unable to read the error is.
            _err = (_r.stderr or '') + (('\n' + _r.stdout) if _r.stdout else '')
            print(f"  python-embed: {repo_name} re-install FAILED "
                  f"(exit {_r.returncode}), full output follows:")
            for _line in (_err.strip() or '(no output captured)').splitlines():
                print(f"    | {_line}")
            return False
    print(f"  python-embed: {repo_name} local clone not found "
          f"(looked in {[os.path.normpath(p) for p in _sibling_repo_candidates(repo_name)]})")
    return False


def _autorepair_corrupt_packages(corruption: list[tuple[str, str]]) -> int:
    """Auto-repair corrupt python-embed packages by deleting the package
    dir + pip-installing it again with --force-reinstall.  Mirrors the
    repair recipe a human would run, but inline so `python scripts/
    build.py` self-corrects without operator intervention.

    Returns the number of packages successfully repaired.  Skips
    packages we can't safely auto-repair (sibling repos with no PyPI
    name — those are handled by the dedicated sibling-deps loop
    further down) and packages whose pip name we can't infer."""
    import subprocess as _sp
    import shutil as _shutil

    sp = os.path.join("python-embed", "Lib", "site-packages")
    by_pkg: dict[str, int] = {}
    for fp, _reason in corruption:
        try:
            rel = os.path.relpath(fp, sp)
            pkg_dir = rel.split(os.sep)[0]
            by_pkg[pkg_dir] = by_pkg.get(pkg_dir, 0) + 1
        except Exception:
            pass

    # Build the import-name → pip-dist-name map BEFORE we start
    # deleting dist-info dirs (deletion races would empty it mid-loop).
    _import_to_pip = _build_import_to_pip_map(sp)

    # Sibling repos aren't on PyPI — collect the ones with corruption and
    # self-heal each ONCE from its local clone after the per-package loop.
    repaired = 0
    _siblings_to_heal: set[str] = set()
    for pkg_dir in sorted(by_pkg.keys()):
        # Derive the pip distribution name.  Three rules in order:
        #   1) Exact match in import → pip map (handles
        #      `chatterbox -> chatterbox-tts`, `perth -> resemble-perth`,
        #      `dac -> descript-audio-codec`)
        #   2) Strip .dist-info / .egg-info suffixes for direct dist
        #      dirs (handles `transformers-5.1.0.dist-info -> transformers`)
        #   3) Fallback: dir name unchanged
        if pkg_dir in _import_to_pip:
            _pip_name = _import_to_pip[pkg_dir]
        else:
            _pip_name = pkg_dir
            for _suf in ('.dist-info', '.egg-info'):
                if _pip_name.endswith(_suf):
                    _pip_name = _pip_name[: -len(_suf)].rsplit('-', 1)[0]
                    # After stripping, also try the import-name lookup
                    # against the bare name in case it disambiguates.
                    if _pip_name in _import_to_pip:
                        _pip_name = _import_to_pip[_pip_name]
                    break
        # Sibling repos: self-heal from the local clone (force-reinstall
        # overwrites the zero-filled copy).  Collected, healed once each below.
        _repo = _owning_sibling_repo(pkg_dir)
        if _repo is not None:
            _siblings_to_heal.add(_repo)
            continue
        if pkg_dir.lower().startswith('hevolvearmor'):
            # Rust+Py module synced (not pip-installed) by build.py's
            # hevolvearmor loop (SHA content-comparator) — not ours to repair.
            print(f"  python-embed: {pkg_dir} corrupt -- deferred to build.py "
                  f"hevolvearmor sync")
            continue
        # Step 1: rm -rf the corrupt dir (pip --force-reinstall alone
        # can leave stray files from the broken install behind)
        _full = os.path.join(sp, pkg_dir)
        try:
            _shutil.rmtree(_full)
        except Exception as _exc:
            print(
                f"  python-embed: failed to remove {pkg_dir}: {_exc} -- "
                f"skipping autorepair"
            )
            continue
        # Step 2: pip install --target <python-embed sp> --force-reinstall
        # --no-deps <pip_name>.  --no-deps because the bundle already
        # carries every required transitive; we only want to repair
        # this one corrupt package without unbounded re-resolution.
        print(f"  python-embed: autorepair pip-install {_pip_name} "
              f"(import={pkg_dir})...")
        _r = _sp.run(
            [sys.executable, "-m", "pip", "install",
             "--target", sp, "--force-reinstall", "--no-deps",
             "--no-build-isolation", "--quiet", _pip_name],
            capture_output=True, text=True, timeout=600,
        )
        if _r.returncode == 0:
            print(f"  python-embed: {_pip_name} repaired OK")
            repaired += 1
        else:
            print(
                f"  python-embed: {_pip_name} repair FAILED: "
                f"{(_r.stderr or _r.stdout or '')[:200]}"
            )
    # Self-heal corrupt sibling repos from their local clones (force-reinstall
    # overwrites the zero-filled files; only runs when corruption was found).
    for _repo in sorted(_siblings_to_heal):
        if _reinstall_sibling_from_local(_repo):
            repaired += 1
    return repaired


# ── Embed ABI helpers (the pre-copy installs AND the post-build copy) ──
def _abi_tag_of_embedded_python(embed_dir):
    """'cp312' for the interpreter that SHIPS, read from its own pythonXY.dll.

    Returns None when it cannot be determined, and every caller must then prune
    nothing: deleting extension modules on a guess is how you ship a bundle that
    imports on the build box and dies on the user's.
    """
    try:
        for name in os.listdir(embed_dir):
            low = name.lower()
            if (low.startswith('python') and low.endswith('.dll')
                    and low[6:-4].isdigit() and len(low[6:-4]) >= 2):
                return 'cp' + low[6:-4]        # python312.dll -> cp312
    except OSError:
        pass
    return None


def _abi_tag_of_this_python():
    """'cp311' for the interpreter running this build: the one cx_Freeze
    freezes Nunba.exe with, and whose pip installs into python-embed below."""
    return f'cp{sys.version_info.major}{sys.version_info.minor}'


def _wrong_abi_orphan(name, names, abi):
    """Base name of `name` when it is an extension module built ONLY for another
    ABI (no `<base>.<abi>*`, `<base>.pyd` or `<base>.py` beside it), else None.

    The one rule for "nothing in this directory can import that module" -- the
    post-build copy's orphan warning and the pre-copy reinstall both ask it.
    """
    if not abi or not name.endswith('.pyd') or '.cp' not in name:
        return None
    tag = name.rsplit('.cp', 1)[1].split('-', 1)[0]
    if f'cp{tag}' == abi:
        return None
    base = name.split('.cp')[0]
    if any(o.startswith(f'{base}.{abi}') for o in names):
        return None
    if f'{base}.py' in names or f'{base}.pyd' in names:
        return None
    return base


def _modules_without_abi_build(pkg_dir, abi):
    """Modules under pkg_dir (relative paths) that ship only for other ABIs.

    Measured 2026-10-21: python-embed (cp312) held ctranslate2 with only
    `_ext.cp311-win_amd64.pyd`, installed by an earlier build whose venv was
    Python 3.11.  The "already present" check skipped it on every later build,
    the post-build copy dropped the cp311 file, and the installed app's
    faster-whisper failed with "module 'ctranslate2' has no attribute
    'StorageView'": voice input transcribed nothing.  [] when abi is unknown.
    """
    if not abi or not os.path.isdir(pkg_dir):
        return []
    out = []
    for dirpath, _dirs, names in os.walk(pkg_dir):
        for n in names:
            base = _wrong_abi_orphan(n, names, abi)
            if base:
                out.append(os.path.relpath(os.path.join(dirpath, base), pkg_dir))
    return sorted(set(out))

def _embed_abi_mismatch(embed_abi, build_abi):
    """Why this build must not run against python-embed, or None when it can.

    The frozen app appends python-embed's site-packages to its path, and every
    pip install below runs on THIS interpreter, so the build's Python and
    python-embed's must be one ABI.  Measured 2026-10-21: a 3.11 venv against
    the 3.12 python-embed built an installer that passed acceptance and
    validation, and shipped without LangChain chat (uuid_utils), Piper TTS
    (onnxruntime) or Whisper (ctranslate2).  An unknown embed ABI is not a
    mismatch: nothing can be said about it, and callers prune nothing on None.
    """
    if not embed_abi or embed_abi == build_abi:
        return None
    return (f"this build runs on Python {sys.version.split()[0]} "
            f"({build_abi}), but python-embed is {embed_abi}.  The installer "
            f"would ship extension modules the app cannot load.  Recreate the "
            f"build venv with the python-embed version (scripts/deps.py "
            f"PYTHON_EMBED_VERSION) and build again.")


def _wheel_for_abi(wheel_names, abi):
    """The newest wheel built for `abi` ('cp312'), by its file-name tag, or
    None.  `-cp312-` is the interpreter tag of a wheel name, so a cp311 or
    cp313 wheel lying beside it is never picked for a cp312 python-embed."""
    if not abi:
        return None
    hits = [w for w in wheel_names if w.endswith('.whl') and f'-{abi}-' in w]
    return sorted(hits)[-1] if hits else None
# ── end embed ABI helpers ──

# The ABI guard runs FIRST: before the integrity scan below (its autorepair and
# sibling reinstall run `sys.executable -m pip install --target python-embed`,
# which would write this venv's ABI into python-embed, a folder that persists
# between builds) and long before setup() freezes Nunba.exe with this Python.
_pre_embed_abi = None
if ('build' in sys.argv or 'build_exe' in sys.argv):
    _pre_embed_abi = _abi_tag_of_embedded_python(os.path.abspath("python-embed"))
    _abi_error = _embed_abi_mismatch(_pre_embed_abi, _abi_tag_of_this_python())
    if _abi_error:
        print(f"ERROR: {_abi_error}")
        sys.exit(1)

_skip_python_embed_copy = False
current_python_embed_hash = None
if os.path.exists("python-embed"):
    _src_corruption = _validate_python_embed_source()
    if _src_corruption:
        print(
            f"[python-embed] {len(_src_corruption)} corrupt file(s) detected "
            f"in source — auto-repairing.  The skip-copy logic below would "
            f"otherwise lock the corruption into every future build "
            f"(witnessed: cycle-7 transformers NULL-byte t3.py persisted "
            f"across reinstalls for weeks)."
        )
        for fp, reason in _src_corruption[:10]:
            print(f"  {fp}  ->  {reason}")
        if len(_src_corruption) > 10:
            print(f"  ... and {len(_src_corruption) - 10} more")
        _repaired = _autorepair_corrupt_packages(_src_corruption)
        print(f"[python-embed] autorepair pass: {_repaired} package(s) "
              f"reinstalled")
        # Re-validate after repair — if anything still corrupt, FAIL
        # so the operator sees what couldn't be fixed (e.g. a sibling
        # repo whose .py was nulled, or a package pip can't reach
        # because the index is offline).
        _src_corruption = _validate_python_embed_source()
        if _src_corruption:
            print(
                f"[BUILD FAILURE] {len(_src_corruption)} file(s) STILL "
                f"corrupt after autorepair — refusing to ship."
            )
            for fp, reason in _src_corruption[:30]:
                print(f"  {fp}  ->  {reason}")
            print()
            # A permission failure is NOT corruption, and the rm -rf recipe
            # below hits the same ERROR_ACCESS_DENIED.  Say so, and give the
            # remedy that actually applies: hand the tree back to normal
            # inheritance -- exactly what build.py:normalize_embed_acl does
            # automatically for an elevated build.
            _perm = [fp for fp, reason in _src_corruption
                     if 'PERMISSION' in reason or 'Permission denied' in reason]
            if _perm:
                print(f"  {len(_perm)} of these are UNREADABLE, not corrupt — "
                      f"an ELEVATED build left python-embed owned by the")
                print("  admin account with no ACE for you.  Fix permissions "
                      "FIRST; rm -rf would hit the same denial:")
                if sys.platform == 'win32':
                    print("    # from an ADMINISTRATOR shell:")
                    print("    icacls python-embed /reset /T /C /Q")
                else:
                    print('    sudo chown -R "$(id -u):$(id -g)" python-embed')
                print()
            print("  Manual repair recipe (run from the Nunba repo root):")
            print("    rm -rf python-embed/Lib/site-packages/<bad-pkg>")
            print("    pip install --target python-embed/Lib/site-packages \\")
            print("        --force-reinstall --no-deps <pip-name>")
            sys.exit(1)
        print("[python-embed] post-repair: source clean, proceeding")

    current_python_embed_hash = get_directory_hash("python-embed")
    build_dir = build_exe_options["build_exe"]
    hash_file = os.path.join(build_dir, "python-embed.hash")

    dest_embed = os.path.join(build_dir, "python-embed")
    if os.path.exists(hash_file) and os.path.isdir(dest_embed):
        with open(hash_file) as f:
            _hash_lines = f.read().strip().splitlines()
        _old_src_hash = _hash_lines[0] if _hash_lines else ''
        _old_dest_hash = _hash_lines[1] if len(_hash_lines) > 1 else _old_src_hash
        if _old_src_hash == current_python_embed_hash:
            # Source unchanged AND validated clean — check if dest
            # matches what we built last time.
            dest_hash = get_directory_hash(dest_embed)
            if dest_hash == _old_dest_hash:
                _skip_python_embed_copy = True
            else:
                print("python-embed build dir is stale/incomplete, will re-copy...")

    if _skip_python_embed_copy:
        print("python-embed unchanged and verified, skipping copy...")

base = None
if sys.platform == "win32":
    base = "Win32GUI"

bdist_msi_options = {
    'upgrade_code': '{B2C3D4E5-F678-9012-CDEF-123456789ABC}',
    'add_to_path': False,
    'initial_target_dir': r'[ProgramFilesFolder]\HevolveAI\Nunba',
    'summary_data': {
        'author': 'HevolveAI',
        'comments': 'Nunba - A Friend, A Well Wisher, Your LocalMind',
        'keywords': 'Nunba, HevolveAI, Agent, LocalMind, Hivemind'
    },
}

version_info = {
    'version': version_win32(),
    'description': 'Nunba - Your Local HARTMind Companion ',
    'company': 'HevolveAI',
    'product': 'Nunba',
    'copyright': '© 2025 HevolveAI',
    'file_version': version_win32(),
}

executables = [
    Executable(
        "app.py",
        base=base,
        target_name="Nunba.exe",
        icon=icon_path,
        shortcut_name="Nunba",
        shortcut_dir="ProgramMenuFolder",
        # manifest not needed — Nunba writes to user dirs (~/.nunba, ~/Documents/Nunba)
        # and the Inno Setup installer handles admin elevation for Program Files install
        uac_admin=False  # No UAC prompt needed — app runs with normal user privileges
    )
]

class bdist_msi_custom(bdist_msi):
    def add_shortcuts(self):
        data_dir = os.path.join(self.bdist_dir, "data")
        for exe in self.distribution.executables:
            exe_name = os.path.basename(exe.target_name)
            exe_path = "[TARGETDIR]" + exe_name

            self.add_shortcut(
                "DesktopShortcut",
                "DesktopFolder",
                "Nunba",
                exe_path,
                None,
                None,
                None,
                None,
                "Nunba - Your LocalMind"
            )

            self.add_shortcut(
                "StartMenuShortcut",
                "ProgramMenuFolder",
                "Nunba",
                exe_path,
                None,
                None,
                None,
                None,
                "Nunba - Your LocalMind"
            )

        # Autostart registry entry
        self.add_registry_entry(
            "AutostartEntry",
            "HKEY_CURRENT_USER",
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            "Nunba",
            "[TARGETDIR]Nunba.exe --background",
            False
        )

        # Register custom protocol: hevolveai://
        self.add_registry_entry(
            "ProtocolMain",
            "HKEY_CLASSES_ROOT",
            "hevolveai",
            "",
            "URL:HevolveAI Protocol",
            False
        )

        self.add_registry_entry(
            "ProtocolFlag",
            "HKEY_CLASSES_ROOT",
            "hevolveai",
            "URL Protocol",
            "",
            False
        )

        self.add_registry_entry(
            "ProtocolIcon",
            "HKEY_CLASSES_ROOT",
            r"hevolveai\DefaultIcon",
            "",
            "[TARGETDIR]Nunba.exe,0",
            False
        )

        self.add_registry_entry(
            "ProtocolCommand",
            "HKEY_CLASSES_ROOT",
            r"hevolveai\shell\open\command",
            "",
            '"[TARGETDIR]Nunba.exe" --protocol "%1"',
            False
        )

        bdist_msi.add_shortcuts(self)

setup(
    name="Nunba",
    version=version_short(),
    description="Nunba - A Friend, A Well Wisher, Your LocalMind",
    author="HevolveAI",
    options={
        "build_exe": build_exe_options,
        "bdist_msi": bdist_msi_options
    },
    executables=executables,
    cmdclass={'bdist_msi': bdist_msi_custom}
)

# ── Post-build: compile raw .py to .pyc and remove source ──
# HARTOS modules are copied as .py via include_files (cx_Freeze doesn't compile
# them because they're not traced via imports). Compile to .pyc so source code
# isn't exposed in the install directory.
if 'build' in sys.argv or 'build_exe' in sys.argv:
    _build_lib = os.path.join(os.path.abspath(build_exe_options["build_exe"]), "lib")
    if os.path.isdir(_build_lib):
        _compiled = 0
        _post_build_failures = []
        for _py_file in glob.glob(os.path.join(_build_lib, "*.py")):
            _base = os.path.splitext(_py_file)[0]
            _pyc_file = _base + ".pyc"
            try:
                py_compile.compile(_py_file, cfile=_pyc_file, doraise=True)
                os.remove(_py_file)
                _compiled += 1
            except py_compile.PyCompileError as _pce:
                # Was: print WARNING + continue.  That let broken bytecode
                # ship to users (the bundled app crashed at first import,
                # not at build time).  Now: collect + abort hard at end.
                _post_build_failures.append((_py_file, str(_pce)))
        if _compiled:
            print(f"Post-build: compiled {_compiled} HARTOS .py files to .pyc in lib/")
        if _post_build_failures:
            print(f"\nPost-build: {len(_post_build_failures)} compile failures - "
                  f"refusing to ship broken bytecode:")
            for _f, _msg in _post_build_failures:
                print(f"  {os.path.basename(_f)}: {_msg}")
            sys.exit(1)
    # Also remove any raw .py files in root (leftover from previous builds)
    _build_root = os.path.abspath(build_exe_options["build_exe"])
    _root_cleaned = 0
    for _hartos_mod in ['hart_intelligence', 'hart_intelligence_entry', 'helper',
                        'helper_ledger', 'create_recipe', 'reuse_recipe',
                        'lifecycle_hooks', 'threadlocal', 'gather_agentdetails',
                        'cultural_wisdom', 'recipe_experience', 'exception_collector',
                        'agent_identity', 'hart_onboarding', 'hartos_speech',
                        'hartos_speech_stitch', 'crossbar_server', 'hart_version']:
        _old_py = os.path.join(_build_root, f"{_hartos_mod}.py")
        if os.path.isfile(_old_py):
            os.remove(_old_py)
            _root_cleaned += 1
    if _root_cleaned:
        print(f"Post-build: removed {_root_cleaned} stale HARTOS .py files from build root")

# ── Post-build gate: lib/hartos must not shadow the complete hartos copy ──
# The hartos package ships twice (see the "includes" note): complete via
# include_files at <root>/hartos/, and as cx_Freeze's traced subset at
# lib/hartos/, which wins on sys.path.  Any module in the complete copy with no
# counterpart in lib/ is UNREACHABLE at runtime, and fails as
# "No module named 'hartos.<name>'" while the file is plainly on disk.
#
# That is not hypothetical: it shipped.  The 2026-08-31 build was missing
# hartos_bootstrap from lib/, so register_all_blueprints never ran and every
# install had zero HARTOS blueprints and no Claude Code endpoint.  Nothing
# failed the build, because a lazily-imported module going missing is invisible
# until runtime.  This gate makes it a build failure instead.
_HARTOS_LIB_EXEMPT = {
    'run_debug',   # dev debug server; imports hart_intelligence_entry at module
                   # level, so freezing it drags the whole app into the trace
    'hart_cli',    # dev-only click CLI, never invoked from the desktop app
}
if 'build' in sys.argv or 'build_exe' in sys.argv:
    _gate_root = os.path.abspath(build_exe_options["build_exe"])
    _src_hartos = os.path.join(_gate_root, 'hartos')
    _lib_hartos = os.path.join(_gate_root, 'lib', 'hartos')
    if os.path.isdir(_src_hartos) and os.path.isdir(_lib_hartos):
        _shipped = {
            os.path.splitext(f)[0] for f in os.listdir(_src_hartos)
            if f.endswith('.py')
        }
        _frozen = {
            os.path.splitext(f)[0] for f in os.listdir(_lib_hartos)
            if f.endswith(('.py', '.pyc'))
        }
        _shadowed = sorted(_shipped - _frozen - _HARTOS_LIB_EXEMPT)
        if _shadowed:
            print(
                "\nPost-build: lib/hartos SHADOWS the complete hartos package "
                "and is missing modules that would be unreachable at runtime:")
            for _m in _shadowed:
                print(f"  hartos.{_m}")
            print(
                "  Fix: add each as \"hartos.<name>\" to build_exe_options"
                "[\"includes\"], or add it to _HARTOS_LIB_EXEMPT with a reason "
                "if it is dev-only and must not ship frozen.")
            sys.exit(1)
        print(f"Post-build: lib/hartos complete "
              f"({len(_shipped - _HARTOS_LIB_EXEMPT)} modules reachable)")

# ── Post-build cleanup: remove stale __pycache__ dirs ──
# cx_Freeze copies source .py files but may also leave behind .pyc caches
# from the source tree. If the .pyc is newer than .py, Python loads the stale
# .pyc and ignores our patched .py → import crashes in frozen mode.
if 'build' in sys.argv or 'build_exe' in sys.argv:
    _build_dir_clean = os.path.abspath(build_exe_options["build_exe"])
    _removed = 0
    for _root, _dirs, _files in os.walk(_build_dir_clean):
        if '__pycache__' in _dirs:
            _pc = os.path.join(_root, '__pycache__')
            try:
                shutil.rmtree(_pc)
                _removed += 1
            except Exception:
                pass
    if _removed:
        print(f"Post-build: removed {_removed} __pycache__ dirs from build")

# ── Post-build: verify .pyc magic numbers match runtime Python ──
# Catches cross-version .pyc files that would cause silent ImportError at runtime.
# The build Python and frozen runtime Python MUST be the same version.
if 'build' in sys.argv or 'build_exe' in sys.argv:
    import importlib.util as _ilu_magic
    _expected_magic = _ilu_magic.MAGIC_NUMBER
    _build_dir_verify = os.path.abspath(build_exe_options["build_exe"])
    _bad_pyc = []
    for _root_v, _dirs_v, _files_v in os.walk(_build_dir_verify):
        for _fv in _files_v:
            if _fv.endswith('.pyc'):
                _fpath = os.path.join(_root_v, _fv)
                try:
                    with open(_fpath, 'rb') as _fh:
                        _file_magic = _fh.read(4)
                    if _file_magic != _expected_magic:
                        _bad_pyc.append((_fpath.replace(_build_dir_verify, ''), _file_magic.hex()))
                except Exception:
                    pass
    if _bad_pyc:
        print(f"[WARNING] {len(_bad_pyc)} .pyc files have WRONG magic number "
              f"(expected {_expected_magic.hex()}):")
        for _bp, _bm in _bad_pyc[:10]:
            print(f"  {_bm} {_bp}")
        if len(_bad_pyc) > 10:
            print(f"  ... and {len(_bad_pyc) - 10} more")
        print("  These will cause 'bad magic number' ImportError at runtime!")
        print("  Fix: ensure build Python matches frozen runtime Python version.")
    else:
        print(f"Post-build: all .pyc files verified (magic={_expected_magic.hex()})")


# ── Post-build: verify dist-info METADATA integrity ──
# (2026-04-27 regression — chatterbox debug session)
# Witnessed: a freeze that shipped python-embed/Lib/site-packages/
# transformers-5.1.0.dist-info/METADATA as 31 KB of pure whitespace
# (no `Name:` header).  Likely cause: an interrupted pip install
# during a prior freeze step left the file half-written, and the
# next build's `shutil.copytree` faithfully copied the corruption
# into the installer.  Every subsequent Nunba install carried the
# same broken file.
#
# Runtime impact: Python's importlib.metadata.packages_distributions()
# walks every dist-info/METADATA and reads `dist.metadata['Name']`.
# Any METADATA without a `Name:` header raises KeyError('Name').
# transformers calls this at module-load time → langchain transitive →
# whole agent stack falls over.  In the Nunba bundle the daemon's
# tick path triggered transformers re-evaluation every 30 s, logging
# "Agent daemon tick error (state reset): 'Name'" repeatedly while
# the Admin Agent Dashboard sat empty.
#
# Two-layer protection:
#   - Runtime: app.py (top) installs a packages_distributions
#     monkey-patch that swallows the KeyError.
#   - Build-time (this hook): scan EVERY dist-info METADATA the
#     bundle is about to ship.  Fail the build if any are corrupt
#     so a broken file never reaches a user installer in the first
#     place.  The runtime patch is belt-and-suspenders; this is
#     the suspenders.
#
# Failure mode:
#   - METADATA file missing entirely  → fail build
#   - METADATA file present but `Name:` header missing → fail build
#   (Both cases reproduce the runtime KeyError.)
if 'build' in sys.argv or 'build_exe' in sys.argv:
    _build_dir_meta = os.path.abspath(build_exe_options["build_exe"])
    _embed_sp_check = os.path.join(
        _build_dir_meta, "python-embed", "Lib", "site-packages",
    )
    if os.path.isdir(_embed_sp_check):
        _bad_meta: list[tuple[str, str]] = []  # (dist_info_dir, reason)
        for _entry in os.listdir(_embed_sp_check):
            _full = os.path.join(_embed_sp_check, _entry)
            if not (os.path.isdir(_full) and _entry.endswith('.dist-info')):
                continue
            _meta_file = os.path.join(_full, 'METADATA')
            if not os.path.isfile(_meta_file):
                _bad_meta.append((_entry, 'METADATA file missing'))
                continue
            try:
                with open(_meta_file, encoding='utf-8', errors='replace') as _fh:
                    _has_name_header = False
                    for _line in _fh:
                        # Multi-line continuation lines start with whitespace;
                        # the header's first occurrence is what matters.
                        if _line.startswith('Name:'):
                            _has_name_header = True
                            break
                        # Bail at first blank line — headers end before body
                        if _line.strip() == '':
                            break
                if not _has_name_header:
                    _bad_meta.append(
                        (_entry, 'no Name: header in METADATA'),
                    )
            except OSError as _exc:
                _bad_meta.append((_entry, f'read error: {_exc}'))
        if _bad_meta:
            print(
                f"[BUILD FAILURE] {len(_bad_meta)} dist-info METADATA file(s) "
                f"are corrupt — Nunba runtime will hit "
                f"KeyError('Name') in importlib.metadata."
                f"packages_distributions().  Reproduces the 2026-04-26 "
                f"agent-daemon tick-error cascade.  Refusing to ship a "
                f"broken installer."
            )
            for _di, _reason in _bad_meta:
                print(f"  {_di}  ->  {_reason}")
            print(
                "  Fix: rebuild python-embed (delete + recreate) or "
                "reinstall the affected packages with "
                "`pip install --target python-embed/Lib/site-packages "
                "--force-reinstall --no-deps <pkg>`."
            )
            sys.exit(1)
        else:
            _total_meta = sum(
                1 for _e in os.listdir(_embed_sp_check)
                if _e.endswith('.dist-info')
            )
            print(
                f"Post-build: all {_total_meta} dist-info/METADATA files "
                f"verified (Name: header present, packages_distributions "
                f"won't blow up at runtime)"
            )


# ── Pre-copy: install TTS packages into python-embed ──
# GPU TTS backends need pip packages in python-embed's site-packages.
# python-embed's own pip is broken (distutils-precedence.pth), so we use
# the BUILD venv's pip with --target to install into python-embed directly.
import subprocess


def _ship_the_real_crossbarhttp(sp):
    """Make python-embed's ``crossbarhttp`` crossbarhttp3's package, or stop
    the build saying why.

    HARTOS posts every Crossbar message (a push handed to central's relay
    among them) through crossbarhttp3's Client, whose package is named
    ``crossbarhttp``.  Hevolve_Database shipped a stub package of that name
    (Client.publish returned {"ok": True} and sent nothing) and the sibling
    install below put it over the real one, so a desktop's relayed pushes
    read as sent and never left (measured 2026-11-23).  Runs after the
    sibling installs, so whatever a sibling ships, the bundle ends with the
    pinned crossbarhttp3 (deps.CORE_DEPS)."""
    from deps import CORE_DEPS, crossbarhttp_is_real
    if crossbarhttp_is_real(sp):
        return
    spec = f"crossbarhttp3=={CORE_DEPS['crossbarhttp3']}"
    print(f"python-embed: crossbarhttp is not crossbarhttp3's package "
          f"(a stub or a broken install); installing {spec}")
    r = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--target", sp, "--upgrade",
         "--force-reinstall", "--no-deps", "--no-build-isolation", spec],
        capture_output=True, text=True, timeout=600)
    if not crossbarhttp_is_real(sp):
        raise SystemExit(
            f"python-embed: crossbarhttp is still not crossbarhttp3's package "
            f"after pip install {spec} (exit {r.returncode}); the app would "
            f"publish nothing over Crossbar.  pip said:\n"
            f"{(r.stderr or '') + (r.stdout or '')}")
    print(f"python-embed: {spec} installed (crossbarhttp is the real package)")
# ── end crossbarhttp check ──


if ('build' in sys.argv or 'build_exe' in sys.argv):
    _embed_sp = os.path.join("python-embed", "Lib", "site-packages")
    if os.path.isdir(_embed_sp):
        # ── Always re-install HARTOS + sibling deps into python-embed ──
        # Editable install in system Python doesn't update python-embed's copy.
        # Must pip install --target into python-embed so the frozen build has
        # the latest code from all sibling repos.
        _sibling_deps = [
            ('HARTOS', 'hart-backend'),
            ('hevolveai', 'hevolveai'),
            ('Hevolve_Database', 'hevolve-database'),
            ('HARTOS/agent-ledger-opensource', 'agent-ledger'),
        ]

        # Install each sibling from a TEMP COPY that excludes heavy non-Python
        # dirs.  HARTOS now vendors the Rust compositor/, whose compositor/target
        # is ~569 MB of tiny incremental-build artifacts; pip copies the WHOLE
        # source tree to build the wheel (it does NOT honour .gitignore), and
        # copying ~100k tiny files on Windows blew past the 900 s pip timeout.
        # The wheel never included compositor anyway (packages.find =
        # core*/integrations*/security*/...), so excluding it (+ venvs/caches/
        # build artifacts) is correct and makes the copy fast.  .git (46 MB) is
        # KEPT so setuptools_scm still stamps the version from the git tag.
        import shutil as _shutil
        import tempfile as _tempfile
        # Windows device names (CON PRN AUX NUL COM1-9 LPT1-9) cannot be
        # opened as files in any case, with or without an extension.  A POSIX
        # shell's `> nul` on Windows writes a REAL file by that name, and
        # copytree then dies on it.  Measured 2026-09-23: HARTOS/nul (a
        # 1,906-byte stray diff, gitignored so git never showed it) stopped
        # the build with "[WinError 87] The parameter is incorrect".  None of
        # these can be package content.  Each letter is a [xX] class because
        # fnmatch is case-sensitive off Windows and the test runs on all OSes.
        _WIN_RESERVED_PATTERNS = [
            _p for _n in ('con', 'prn', 'aux', 'nul',
                          *(f'com{_i}' for _i in range(1, 10)),
                          *(f'lpt{_i}' for _i in range(1, 10)))
            for _cls in [''.join(f'[{_c}{_c.upper()}]' if _c.isalpha() else _c
                                 for _c in _n)]
            for _p in (_cls, _cls + '.*')
        ]
        _IGNORE_HEAVY = _shutil.ignore_patterns(
            *_WIN_RESERVED_PATTERNS,
            # Rust sub-projects + their build output (compositor 576M;
            # claw_native 1.6G).  'target' catches any cargo build dir anywhere.
            # None is a Python package (packages.find = core*/integrations*/
            # security*/hart_sdk*/agent_ledger*), so the wheel never needs them.
            'compositor', 'claw_native', 'target',
            # dev venvs + caches + IDE/build artifacts
            'venv', 'venv311', '.venv', 'node_modules', '__pycache__',
            '.pytest_cache', '.mypy_cache', '.pycharm_plugin', 'build', 'dist',
            '*.egg-info',
            # binary blobs the wheel NEVER bundles (package-data is text/web
            # only: yaml/yml/json/txt/md/js/svg/css), so dropping them from the
            # build copy is safe and keeps it lean:
            '*.gguf', '*.bin', '*.safetensors', '*.onnx', '*.pt', '*.pth',
            '*.ckpt', '*.db', '*.sqlite', '*.sqlite3', '*.zip', '*.tar',
            '*.tar.gz', '*.tgz', '*.7z', '*.mp4', '*.mov', '*.iso',
            # SQLite WAL sidecars.  fnmatch's '*.db' does NOT match
            # 'foo.db-shm', so excluding the database while copying its two
            # companions left the build copying memory-mapped files that are
            # locked whenever ANY process has the DB open.  2026-08-17 the
            # build died here:
            #   HARTOS/agent_data/hevolve_database.db-shm
            #   [WinError 33] another process has locked a portion of the file
            # That made the build non-deterministic -- it passed or failed on
            # whether a test run or the installed app happened to hold the DB.
            '*.db-shm', '*.db-wal', '*.db-journal',
            '*.sqlite-shm', '*.sqlite-wal', '*.sqlite-journal',
            '*.sqlite3-shm', '*.sqlite3-wal', '*.sqlite3-journal',
            # Runtime logs a sibling happened to leave in its working tree.
            # Measured 2026-08-20 in the shipped bundle:
            #   hevolveai/server/logs/  79 files  59 MB
            # dated 2026-01-16/17 -- seven-month-old rotated WAMP publisher
            # logs, four of them at the 10 MB rotation cap.  They rode the
            # sibling copy into python-embed and out into the installer, which
            # is the whole of the +9.5 MB the 2026-08-19 23:07 build gained
            # even though it also DROPPED 147 dead cp310 .pyd.
            #
            # 'logs' catches the directory wherever it sits; the globs catch
            # loose files and rotated siblings, because fnmatch's '*.log' does
            # NOT match 'foo.log.1' -- the same trap that made '*.db' miss
            # '*.db-shm' above.
            'logs', '*.log', '*.log.[0-9]', '*.log.[0-9][0-9]',
            # Tensorboard run dirs are runtime telemetry, never package data
            # (packages.find = core*/integrations*/security*/hart_sdk*/
            # agent_ledger* — no 'runs').  2026-08-24 the sibling copy died
            # mid-way through hevolveai/runs/_pytest (462 MB of tfevents,
            # WinError 112 disk full).
            'runs')

        def _ignore_staging(src, names):
            """_IGNORE_HEAVY, plus any virtualenv whatever it is named.

            fnmatch matches whole names, so the 'venv'/'.venv' entries above
            miss every other spelling.  Measured 2026-10-21: the copy sat in
            HARTOS/venv-hart/ (2.5 GB, ~43k files) with 18,614 files already
            in %TEMP%.  A virtualenv always has pyvenv.cfg at its root -- the
            same test HARTOS's code hash uses
            (security/node_integrity._is_foreign_tree).
            """
            ignored = set(_IGNORE_HEAVY(src, names))
            ignored.update(n for n in names if os.path.isfile(
                os.path.join(src, n, 'pyvenv.cfg')))
            return ignored

        _PKG_TMP_PREFIX = 'hart-freeze-pkg-'

        def _rmtree_loudly(path, label):
            """Remove `path`, retrying briefly, and SAY SO if it survives.

            The old cleanup was `rmtree(..., ignore_errors=True)`, which cannot
            report its own failure.  On Windows it routinely loses to the very
            lock this file documents above ("[WinError 33] another process has
            locked a portion of the file"), so the dir stayed and nobody knew.
            Measured 2026-08-19: 36 orphaned hart-freeze-pkg-* dirs totalling
            2,237.8 MB in %TEMP%, oldest 2026-08-04 — one per build, 15 days.
            A cleanup that swallows its own errors is not a cleanup.

            WHY A PLAIN rmtree COULD NEVER HAVE WORKED HERE, retries included:
            git marks its object store read-only, copytree preserves that, and
            Windows refuses to delete a read-only file.  Diagnosed on one of the
            orphans: PermissionError [WinError 5] on
            .git/objects/00/03e7a5..., with 3721 of 3721 files read-only.  And
            .git is KEPT on purpose (see _IGNORE_HEAVY above — setuptools_scm
            needs it to stamp the version), so this is not avoidable by copying
            less.  Clear the read-only bit first, THEN remove.

            Done as an explicit pre-pass rather than rmtree's error hook because
            that hook changed name in 3.12 (onerror -> onexc); a pre-pass works
            the same on every version the build might run under.

            The write bit is ADDED to the existing mode, not set alone: a bare
            chmod(S_IWRITE) leaves a POSIX directory at 0o200, unlistable, so
            os.walk skipped it and rmtree then failed on it (CI, Linux and
            macOS, tests/test_build_tmp_sweep.py).  Windows reads only the
            write bit, so there it is the same call as before.
            """
            import stat as _stat
            for _attempt in range(3):
                try:
                    for _r, _ds, _fs in os.walk(path):
                        for _n in _ds + _fs:
                            _p = os.path.join(_r, _n)
                            try:
                                os.chmod(_p, os.stat(_p).st_mode | _stat.S_IWRITE)
                            except OSError:
                                pass          # best effort; rmtree reports below
                    _shutil.rmtree(path)
                    return True
                except FileNotFoundError:
                    return True
                except OSError:
                    if _attempt < 2:
                        import time as _t
                        _t.sleep(0.5)          # transient lock: let it clear
            print(f"  WARN: could not remove {label} temp dir, left behind: {path}")
            return False

        # A staging dir younger than this is assumed to belong to a build that
        # is still running, and is NEVER swept.  Deliberately far longer than
        # any real build (the 2026-08-19 release build compiled in 765s and
        # took well under an hour end to end), so the guard costs one extra
        # build's worth of orphan at most while making the sweep safe on its
        # own terms.
        #
        # Why not rely on build.py's BUILD-LOCK: it does exit(2) on a
        # concurrent build, but it also prints "could not write lock ...;
        # proceeding without lock" and continues when the lock file cannot be
        # written, and setup_freeze_nunba.py can be invoked directly without
        # going through build.py at all.  A sweep that deletes another build's
        # in-use staging dir would be a far worse bug than the leak it fixes,
        # so it must not depend on someone else's lock.
        _PKG_TMP_MIN_AGE_S = 6 * 60 * 60

        def _sweep_stale_pkg_tmp():
            """Delete hart-freeze-pkg-* left by EARLIER builds.

            Self-healing across runs: even if this build's own cleanup loses a
            race, the next build reclaims the space instead of accumulating it.
            Only touches our own prefix, only dirs older than
            _PKG_TMP_MIN_AGE_S, and never the dir this run is using (created
            after this sweep).
            """
            _root = _tempfile.gettempdir()
            _freed = _n = 0
            import time as _t
            _now = _t.time()
            try:
                _entries = os.listdir(_root)
            except OSError:
                return
            for _name in _entries:
                if not _name.startswith(_PKG_TMP_PREFIX):
                    continue
                _p = os.path.join(_root, _name)
                if not os.path.isdir(_p):
                    continue
                try:
                    if (_now - os.path.getmtime(_p)) < _PKG_TMP_MIN_AGE_S:
                        continue          # a build may still be using it
                except OSError:
                    continue              # cannot age it -> do not touch it
                try:
                    _sz = sum(os.path.getsize(os.path.join(_r, _f))
                              for _r, _d, _fs in os.walk(_p) for _f in _fs)
                except OSError:
                    _sz = 0
                if _rmtree_loudly(_p, 'stale package'):
                    _freed += _sz
                    _n += 1
            if _n:
                print(f"  swept {_n} stale {_PKG_TMP_PREFIX}* dir(s), "
                      f"freed {_freed / 1048576:.1f} MB")

        _sweep_stale_pkg_tmp()

        def _pip_install_sibling(_sib_path):
            """Copy the sibling minus the heavy dirs, then pip-install the copy
            into python-embed.  Returns the pip CompletedProcess."""
            _tmp = _tempfile.mkdtemp(prefix=_PKG_TMP_PREFIX)
            _dst = os.path.join(_tmp,
                                os.path.basename(os.path.normpath(_sib_path)))
            try:
                _shutil.copytree(_sib_path, _dst, ignore=_ignore_staging,
                                 symlinks=True)
                return subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--no-deps",
                     "--no-build-isolation", "--force-reinstall",
                     "--target", _embed_sp, "--upgrade", _dst],
                    capture_output=True, text=True, timeout=900)
            finally:
                _rmtree_loudly(_tmp, 'package staging')

        for _sib_dir, _pkg_name in _sibling_deps:
            _sib_path = os.path.join(_project_root, _sib_dir)
            if os.path.isdir(_sib_path) and (
                os.path.isfile(os.path.join(_sib_path, 'pyproject.toml')) or
                os.path.isfile(os.path.join(_sib_path, 'setup.py'))
            ):
                print(f"python-embed: re-installing {_pkg_name} from {_sib_dir}...")
                # --force-reinstall: pip's default skips files that
                # appear satisfied — but a partial-write from a prior
                # interrupted install can leave a corrupt .py that
                # still appears "installed".  Forcing reinstall
                # overwrites byte-for-byte, so the cycle-7 NULL-byte
                # transformers/.../t3.py class of bug self-heals on
                # every freeze build instead of being silently
                # propagated by hash-equal source.
                _r = _pip_install_sibling(_sib_path)
                if _r.returncode == 0:
                    print(f"python-embed: {_pkg_name} updated OK")
                else:
                    print(f"python-embed: {_pkg_name} update FAILED: {_r.stderr[:200]}")

        # After every sibling: an older Hevolve_Database still carries the
        # crossbarhttp stub, and a past build left it in python-embed.
        _ship_the_real_crossbarhttp(_embed_sp)

        # ── Sanitize hevolveai METADATA — strip dependency-tree leak ──
        # hevolveai's setup.py declares torch / transformers / peft / bitsandbytes
        # / qwen-vl-utils / vector-quantize-pytorch / etc.  pip writes all of
        # those into hevolveai-<ver>.dist-info/METADATA as Requires-Dist lines,
        # which end up shipped inside the bundle and reveal the entire
        # architecture stack to anyone who unzips the installer.
        #
        # We cannot delete the dist-info directory -- it's required by:
        #   * HARTOS security/source_protection.py (reads importlib.metadata.
        #     metadata('hevolveai') to classify install trust tier)
        #   * HARTOS scripts/compile_hevolveai.py (reads version('hevolveai')
        #     for signed manifest generation)
        #   * Nunba scripts/build.py:840-860 (explicit "keep all dist-info"
        #     policy — prior strips caused repeated transformers/filelock/
        #     tqdm import failures)
        #
        # What we CAN do is rewrite METADATA to keep only the fields that
        # importlib.metadata consumers need (Name, Version, Summary, optional
        # Author) while dropping Requires-Dist / Description / Classifier
        # blocks that leak internals.  RECORD / WHEEL / INSTALLER /
        # direct_url.json are preserved untouched.
        try:
            import glob as _glob
            _dist_info_dirs = _glob.glob(os.path.join(_embed_sp, 'hevolveai-*.dist-info'))
            for _di in _dist_info_dirs:
                _meta_path = os.path.join(_di, 'METADATA')
                if not os.path.isfile(_meta_path):
                    continue
                _name, _version, _summary = 'hevolveai', '0.1.0', 'HevolveAI compiled binary'
                with open(_meta_path, encoding='utf-8', errors='replace') as _mf:
                    for _ln in _mf:
                        _lns = _ln.rstrip()
                        if _lns.startswith('Name:'):
                            _name = _lns.split(':', 1)[1].strip() or _name
                        elif _lns.startswith('Version:'):
                            _version = _lns.split(':', 1)[1].strip() or _version
                        elif _lns.startswith('Summary:'):
                            _summary = _lns.split(':', 1)[1].strip() or _summary
                        elif _lns == '' or (not _lns.startswith(('Name:', 'Version:',
                                    'Summary:', 'Metadata-Version:'))):
                            # Body starts — stop parsing headers (don't read
                            # Requires-Dist / Description into memory).
                            if _lns == '':
                                break
                _stub = (
                    'Metadata-Version: 2.1\n'
                    f'Name: {_name}\n'
                    f'Version: {_version}\n'
                    f'Summary: {_summary}\n'
                )
                with open(_meta_path, 'w', encoding='utf-8') as _mf:
                    _mf.write(_stub)
                print(f"python-embed: sanitized METADATA at {os.path.relpath(_meta_path, _embed_sp)}")
        except Exception as _san_err:
            # Non-fatal: if sanitization fails the bundle still builds
            # (just with the leaky METADATA intact).  Log so it's visible.
            print(f"python-embed: METADATA sanitization WARN: {_san_err}")

        # ── Phase 2 — HevolveArmor wiring ─────────────────────────────
        # Produce an encrypted .enc bundle of hevolveai via HARTOS's
        # producer (scripts/armor_hevolveai.py), install the hevolvearmor
        # decryption loader package into python-embed, and stage the
        # bundle + key under build/Nunba/vendor/hevolveai_armored/ so the
        # frozen app exports HEVOLVE_ARMORED_DIR / HEVOLVE_ARMOR_KEY_FILE
        # at startup (see app.py).  This pipeline is the "only at runtime
        # and only via HevolveArmor" path the user requires; the raw
        # hevolveai install into python-embed is kept as a fallback for
        # now and will be removed in a later hardening pass once every
        # Nunba site has switched over to the armored loader.  Failures
        # here are logged but non-fatal so a missing Rust toolchain or
        # absent hevolvearmor wheel doesn't break the whole build.
        _hartos_root = os.path.join(_project_root, 'HARTOS')
        _armor_producer = os.path.join(_hartos_root, 'scripts', 'armor_hevolveai.py')
        _hevolveai_src = os.path.join(_project_root, 'hevolveai', 'src', 'hevolveai')
        _armor_pkg_dir = os.path.join(_hartos_root, 'hevolvearmor')
        _armor_stage = os.path.abspath(
            os.path.join(build_exe_options["build_exe"],
                         'vendor', 'hevolveai_armored'))
        _armor_modules = os.path.join(_armor_stage, 'modules')
        _armor_keyfile = os.path.join(_armor_stage, '_key.bin')

        # Step 1: encrypt hevolveai → build/Nunba/vendor/hevolveai_armored/modules/
        if os.path.isfile(_armor_producer) and os.path.isdir(_hevolveai_src):
            os.makedirs(_armor_stage, exist_ok=True)
            print(f"HevolveArmor: encrypting hevolveai -> {_armor_modules}")
            _r = subprocess.run(
                [sys.executable, _armor_producer,
                 '--source', _hevolveai_src,
                 '--output', _armor_modules,
                 '--key-file', _armor_keyfile,
                 '--quiet'],
                capture_output=True, text=True, timeout=600)
            if _r.returncode == 0:
                print(f"HevolveArmor: encryption OK "
                      f"({os.path.relpath(_armor_modules, _project_root)})")
            else:
                print(f"HevolveArmor: encryption FAILED (non-fatal): "
                      f"{(_r.stderr or _r.stdout)[:400]}")
        else:
            print(f"HevolveArmor: producer or source absent, skipping "
                  f"(producer={os.path.isfile(_armor_producer)}, "
                  f"src={os.path.isdir(_hevolveai_src)})")

        # Step 2: install hevolvearmor decryption loader into python-embed.
        # Uses a pre-built wheel for python-embed's own ABI if present in
        # HARTOS/hevolvearmor/target/wheels/; falls back to the source
        # directory (pip will invoke maturin if available).  The loader
        # ships a Rust _native.<abi>-win_amd64.pyd, so the wheel must match
        # the ABI python-embed ships (_pre_embed_abi, read from its own
        # pythonXY.dll), not a hard-coded cp312.  The guard above made sure
        # this build's Python has that ABI; it is the fallback when the
        # embed's is unknown.
        if os.path.isdir(_armor_pkg_dir):
            _armor_wheels = os.path.join(_armor_pkg_dir, 'target', 'wheels')
            _armor_whl = None
            if os.path.isdir(_armor_wheels):
                _picked = _wheel_for_abi(
                    os.listdir(_armor_wheels),
                    _pre_embed_abi or _abi_tag_of_this_python())
                if _picked:
                    _armor_whl = os.path.join(_armor_wheels, _picked)
            _install_target = _armor_whl or _armor_pkg_dir
            print(f"HevolveArmor: installing loader into python-embed from "
                  f"{os.path.relpath(_install_target, _project_root)}")
            _r = subprocess.run(
                [sys.executable, '-m', 'pip', 'install', '--no-deps',
                 '--target', _embed_sp, '--upgrade', _install_target],
                capture_output=True, text=True, timeout=900)
            if _r.returncode == 0:
                print("HevolveArmor: loader install OK")
            else:
                print(f"HevolveArmor: loader install FAILED (non-fatal): "
                      f"{(_r.stderr or _r.stdout)[:400]}")
        else:
            print(f"HevolveArmor: loader package absent at {_armor_pkg_dir}, "
                  f"skipping")

        # Invalidate hash cache — sibling deps changed python-embed contents
        _skip_python_embed_copy = False
        current_python_embed_hash = get_directory_hash("python-embed")

        _tts_deps = [
            # NOTE: torch is NOT installed here. python-embed ships a minimal
            # torch stub (0.0.0) that satisfies import checks without loading
            # native DLLs. Full torch (CPU or CUDA) is installed at RUNTIME
            # to ~/.nunba/site-packages/ by install_gpu_torch().
            # Installing full torch here causes stack overflow: torch.__init__
            # loads _C.pyd → needs torch_cpu.dll → DLL loader recurses → crash.
            ("chatterbox-tts", "chatterbox-tts", "chatterbox", []),
            # pyloudnorm — chatterbox(_turbo) imports it for loudness
            # normalisation, but chatterbox-tts is installed --no-deps
            # (loop below), so this transitive is skipped and the worker
            # crashes at load with `ModuleNotFoundError: No module named
            # 'pyloudnorm'` (witnessed 2026-06-24 — gpu_worker's runtime
            # self-heal then churned the GIL).  Bundle it explicitly so
            # chatterbox_turbo ships working; the numpy/scipy it needs are
            # already present from the torch/TTS stack (--no-deps safe).
            ("pyloudnorm", "pyloudnorm", "pyloudnorm", []),
            # Piper — canonical CPU-only TTS baseline.  ~30MB, no
            # transformers / torch / CUDA needed.  Bundled so the ladder
            # ALWAYS has a working last-resort engine when every GPU
            # backend fails (chatterbox VRAM-rejected, F5 missing, etc).
            # Without this, `tts.piper_tts._init_piper` logs
            # "piper-tts not installed" inside the bundled exe and the
            # whole TTS pipeline ends up at "No TTS engine available".
            ("piper-tts", "piper-tts", "piper", []),
            ("parler-tts", "parler-tts", "parler_tts", []),
            # descript-audio-codec ships the top-level `dac` package that
            # parler_tts.dac_wrapper imports via `from dac.model import DAC`.
            # Without this, indic_parler crashes at load with:
            #     ModuleNotFoundError: No module named 'dac'
            # Witnessed user-facing failure 2026-04-21 in
            # integrations/service_tools/gpu_worker.py when running
            # indic_parler_tool._load() from the bundled python-embed.
            # parler_tts's own setup.py pins this as a dep but cx_Freeze's
            # --target install at bundle time doesn't resolve transitives
            # for ALL paths; explicit addition here keeps the bundle sound.
            ("descript-audio-codec", "descript-audio-codec", "dac", []),
            # STT — CTranslate2 bundles platform-specific CUDA runtime
            ("faster-whisper", "faster-whisper", "faster_whisper", []),
            ("ctranslate2", "ctranslate2", "ctranslate2", []),
            # ── Mid-VRAM coverage tier (added 2026-04-29) ───────────
            # Three new engines that fill the 1–3 GB bucket so every
            # SUPPORTED_LANG_DICT code has at least one ≤3 GB engine
            # in its preference ladder.
            #
            # MeloTTS (myshell-ai) — 6 langs (en/es/fr/zh/ja/ko), neural,
            # CPU-friendly real-time inference, ~1.5 GB VRAM.  Ships
            # `melotts` PyPI package with `melo` import root.
            # `gpu_worker._maybe_self_heal_from_line` catches transitive
            # imports MyShell forgot to declare in install_requires
            # (witnessed for chatterbox-tts; same self-heal applies here).
            ("melotts", "melotts", "melo", []),
            # XTTS-v2 (coqui-tts) is NOT bundled here.  The HARTOS registry
            # runs it in its own venv (tts_router: install_target='venv'),
            # and a python-embed copy can never work: coqui-tts 0.27.5 (the
            # newest release) imports transformers.pytorch_utils
            # .isin_mps_friendly, gone in the bundled transformers 5.1, and
            # --no-deps left 12 of its 21 declared requirements out anyway.
            # Measured 2026-09-20 on the installed build: the bundled copy
            # made `TTS` importable-looking, so every voiced turn spent 27 s
            # on an xtts worker that died at import before falling back to
            # Piper.  The prune below removes the copy older bundles carry.
            # MMS-TTS (Meta's 1100+ language VITS) — uses `transformers`
            # (already bundled) + `soundfile` (already a transitive of
            # the bigger TTS engines).  No NEW pip install line is
            # strictly necessary; the entry is here so the bundle
            # accountant explicitly knows MMS-TTS is in scope and can
            # optionally pre-pull a tiny smoke checkpoint at first run.
            # We list `transformers` to make the dependency explicit
            # without re-downloading (--no-deps + `_check_path` skip
            # short-circuits when the package is already present).
            ("mms-tts (transformers)", "transformers", "transformers", []),
        ]
        for _pkg_label, _pip_name, _import_name, _extra_args in _tts_deps:
            _check_path = os.path.join(_embed_sp, _import_name)
            _present = (os.path.isdir(_check_path)
                        or os.path.isfile(_check_path + '.py'))
            _unloadable = _modules_without_abi_build(_check_path, _pre_embed_abi)
            if _present and not _unloadable:
                print(f"python-embed: {_pkg_label} already present")
                continue
            if _unloadable:
                print(f"python-embed: {_pkg_label} present but {len(_unloadable)} "
                      f"module(s) have no {_pre_embed_abi} build "
                      f"({', '.join(_unloadable[:3])}) -- reinstalling")
            else:
                print(f"python-embed: installing {_pkg_label} via --target...")
            _pip_cmd = [sys.executable, "-m", "pip", "install", _pip_name,
                        "--target", _embed_sp, "--no-deps", "--quiet"] + _extra_args
            if _unloadable:
                _pip_cmd.append("--upgrade")   # --target replaces only with it
            _r = subprocess.run(_pip_cmd, capture_output=True, text=True, timeout=300)
            if _r.returncode == 0:
                print(f"python-embed: {_pkg_label} installed OK")
            else:
                print(f"python-embed: {_pkg_label} install FAILED (non-fatal): {_r.stderr[:150]}")

        # Prune the python-embed copy of coqui-tts that earlier builds carried
        # (see the XTTS-v2 note in _tts_deps above): the registry runs XTTS in
        # its own venv, and this copy can only make the engine look installed
        # and fail at import.  The build box's python-embed persists between
        # builds, so a removed _tts_deps entry alone never removes the files.
        for _stale_name in ('TTS',) + tuple(
                _d for _d in os.listdir(_embed_sp)
                if _d.startswith('coqui_tts-') and _d.endswith('.dist-info')):
            _stale_path = os.path.join(_embed_sp, _stale_name)
            if os.path.isdir(_stale_path):
                shutil.rmtree(_stale_path, ignore_errors=True)
                print(f"python-embed: pruned {_stale_name} (XTTS runs from its venv)")

# ── Post-build: copy python-embed via shutil.copytree ──
# cx_Freeze's include_files doesn't reliably copy dot-prefixed directories
# (e.g. sklearn/.libs/) so we do the entire python-embed copy ourselves.
if ('build' in sys.argv or 'build_exe' in sys.argv) and not _skip_python_embed_copy:
    _build_dir_embed = os.path.abspath(build_exe_options["build_exe"])
    _src_embed = os.path.abspath("python-embed")
    _dst_embed = os.path.join(_build_dir_embed, "python-embed")
    if os.path.isdir(_src_embed):
        print("Post-build: copying python-embed via copytree...")

        # Overwrite in place — avoids rmtree failures from Windows file locks.
        # Retry individual file copies that fail (locked DLLs from stale processes).
        def _robust_copy(src, dst, *, follow_symlinks=True):
            """Copy with retry for locked files."""
            for _attempt in range(3):
                try:
                    shutil.copy2(src, dst)
                    return dst
                except PermissionError:
                    if _attempt < 2:
                        import time as _t; _t.sleep(1)
                    else:
                        print(f"  WARN: cannot overwrite {os.path.basename(dst)} (locked)")
                        return dst

        # Drop payload the bundled interpreter can NEVER load.  Measured on the
        # 2026-08-19 install, inside python-embed/Lib/site-packages/hevolveai:
        #   *.stale          5.6 MB / 14 files   (leftover build artifacts)
        #   cp310 .pyd      24.7 MB / 147 files  (bundle runs python312.dll)
        #   cp312 .pyd      21.9 MB / 142 files  (the live set)
        # i.e. 30.3 MB of a 54 MB package was unloadable — 56% of it.
        #
        # Safe by CPython's own import rules, not by assumption: for module
        # `foo`, 3.12 only ever considers `foo.cp312-win_amd64.pyd` and
        # `foo.pyd`.  A cp310-tagged file matches neither name, and nothing
        # imports a `.pyd.stale` at all.
        #
        # The ABI is READ FROM THE EMBEDDED INTERPRETER (its own pythonXY.dll),
        # not from the building process and not hardcoded — the build host's
        # Python is not necessarily the one that ships, and a hardcoded 'cp312'
        # silently starts deleting the LIVE set the day python-embed is upgraded.
        _embed_abi = _abi_tag_of_embedded_python(_src_embed)
        print(f"  python-embed ABI: {_embed_abi or 'UNKNOWN (no pruning)'}")

        # Dropping a wrong-ABI module is only harmless when the SAME module also
        # ships for the shipping ABI.  When it does not, that module is already
        # dead in the installed app (nothing can import it) and pruning would
        # hide the fact.  Measured 2026-08-19: 141 hevolveai modules shipped
        # both cp310+cp312, but SIX shipped cp310 ONLY, with no .py and no bare
        # .pyd fallback — free_energy, semantic_causal_recall, latent_dynamics,
        # qwen_vl_wrapper, shard_executor, state_integrity.  Those Cython
        # modules were never rebuilt for 3.12.  Warn, loudly, per build.
        _orphans = []

        def _ignore_unloadable(dirpath, names):
            drop = set()
            for n in names:
                if n.endswith('.stale'):
                    drop.add(n)
                elif _embed_abi and n.endswith('.pyd') and '.cp' in n:
                    # 'mod.cp310-win_amd64.pyd' -> 'cp310'
                    tag = n.rsplit('.cp', 1)[1].split('-', 1)[0]
                    if f'cp{tag}' != _embed_abi:
                        drop.add(n)
                        base = _wrong_abi_orphan(n, names, _embed_abi)
                        if base:
                            _orphans.append(os.path.join(dirpath, base))
            return drop

        shutil.copytree(_src_embed, _dst_embed, dirs_exist_ok=True,
                        copy_function=_robust_copy, ignore=_ignore_unloadable)

        if _orphans:
            # NOT fatal: these modules are already unimportable in the shipped
            # app (that is what "no same-ABI build" means), so failing the build
            # would block a release over a defect the release does not
            # introduce.  But it must never be silent — this is the signal that
            # a Cython module was not rebuilt for the shipping interpreter.
            print(f"  WARNING: {len(_orphans)} module(s) have NO {_embed_abi} "
                  f"build and no .py/.pyd fallback — already dead in the app:")
            for _o in sorted(_orphans):
                print(f"    - {os.path.relpath(_o, _src_embed)}")
            print("  Rebuild these for "
                  f"{_embed_abi} or drop them from the package.")

        # Clean orphans: files AND empty dirs in dest that don't exist in source
        _orphan_count = 0
        for _root, _dirs, _files in os.walk(_dst_embed, topdown=False):
            _rel = os.path.relpath(_root, _dst_embed)
            _src_dir = os.path.join(_src_embed, _rel)
            # Remove orphan files
            for _f in _files:
                if not os.path.exists(os.path.join(_src_dir, _f)):
                    try:
                        os.remove(os.path.join(_root, _f))
                        _orphan_count += 1
                    except OSError:
                        pass
            # Remove empty directories (topdown=False ensures children first)
            if _root != _dst_embed and not os.path.isdir(_src_dir):
                try:
                    os.rmdir(_root)  # only succeeds if empty
                    _orphan_count += 1
                except OSError:
                    pass

        if _orphan_count:
            print(f"Post-build: cleaned {_orphan_count} orphan files/dirs from python-embed")
        print(f"Post-build: python-embed copied ({_src_embed} -> {_dst_embed})")

        # ── Remove distutils-precedence.pth ──
        # setuptools writes this .pth file which imports _distutils_hack at startup.
        # _distutils_hack isn't bundled in python-embed → breaks ALL pip installs
        # at runtime (CUDA torch, chatterbox-tts, indic-parler, f5-tts).
        _pth_file = os.path.join(_dst_embed, 'Lib', 'site-packages',
                                  'distutils-precedence.pth')
        if os.path.exists(_pth_file):
            os.remove(_pth_file)
            print("Post-build: removed distutils-precedence.pth (fixes runtime pip)")

        # ── Copy unittest into python-embed ──
        # transformers/testing_utils.py imports unittest (transitively via Indic Parler TTS).
        # Can't add to cx_Freeze packages (causes stack overflow from deep mock imports).
        # Can't rely on cx_Freeze auto-detect (not in app.py import chain).
        # Direct file copy is the safe path.
        _unittest_dst = os.path.join(_dst_embed, 'Lib', 'unittest')
        if not os.path.isdir(_unittest_dst):
            import sysconfig
            _stdlib = sysconfig.get_paths()['stdlib']
            _unittest_src = os.path.join(_stdlib, 'unittest')
            if os.path.isdir(_unittest_src):
                shutil.copytree(_unittest_src, _unittest_dst)
                print(f"Post-build: copied unittest to python-embed ({_unittest_src})")
            else:
                print("WARNING: unittest not found in stdlib — TTS may fail")

        # ── torch CPU is bundled (real, not a stub) ──
        # Provides functional CPU inference for all packages at startup.
        # At runtime, if GPU detected, CUDA torch is installed to
        # ~/.nunba/site-packages/ which is first on sys.path → shadows CPU torch.

        # ── Fix torch._C conflict ──
        # PyTorch ships with both torch/_C.cp312-win_amd64.pyd (the real compiled
        # extension) AND torch/_C/ (a directory with .pyi type-hint stubs).
        # Python's import system resolves the directory first, which causes:
        #   "Failed to load PyTorch C extensions: It appears that PyTorch has
        #    loaded the `torch/_C` folder of the PyTorch repository rather than
        #    the C extensions"
        # Fix: remove the torch/_C/ package directory so the .pyd loads correctly.
        _torch_c_dir = os.path.join(_dst_embed, 'Lib', 'site-packages', 'torch', '_C')
        _torch_c_pyd = os.path.join(_dst_embed, 'Lib', 'site-packages', 'torch',
                                     '_C.cp312-win_amd64.pyd')
        if os.path.isdir(_torch_c_dir) and os.path.isfile(_torch_c_pyd):
            shutil.rmtree(_torch_c_dir)
            print("Post-build: removed torch/_C/ stub directory (keeps _C.pyd extension)")
        # Also remove torch/_C_flatbuffer/ if present (same type-hint conflict)
        _torch_c_fb = os.path.join(_dst_embed, 'Lib', 'site-packages', 'torch', '_C_flatbuffer')
        if os.path.isdir(_torch_c_fb):
            _fb_pyd = [f for f in os.listdir(os.path.join(_dst_embed, 'Lib', 'site-packages', 'torch'))
                       if f.startswith('_C_flatbuffer') and f.endswith('.pyd')]
            if _fb_pyd:
                shutil.rmtree(_torch_c_fb)
                print("Post-build: removed torch/_C_flatbuffer/ stub directory")

# ── Post-build: strip HevolveAI source from python-embed ──
# HevolveAI is proprietary — compile to .pyc and remove raw .py source.
# Uses the same approach as HARTOS/scripts/compile_hevolveai.py.
if 'build' in sys.argv or 'build_exe' in sys.argv:
    _build_dir_hv = os.path.abspath(build_exe_options["build_exe"])
    _hv_sp = os.path.join(_build_dir_hv, "python-embed", "Lib", "site-packages")
    _hv_stripped = 0
    for _hv_pkg in ("hevolveai", "embodied_ai"):
        _hv_dir = os.path.join(_hv_sp, _hv_pkg)
        if not os.path.isdir(_hv_dir):
            continue
        # Compile .py → .pyc (optimize=2: strip docstrings + asserts)
        compileall.compile_dir(_hv_dir, quiet=2, force=True, optimize=2)
        # Strip .py source, keep only .pyc
        for _hv_root, _hv_dirs, _hv_files in os.walk(_hv_dir):
            for _hf in _hv_files:
                if _hf.endswith('.py'):
                    _hf_path = os.path.join(_hv_root, _hf)
                    if _hf == '__init__.py':
                        # Stub — needed for package discovery
                        with open(_hf_path, 'w') as _sf:
                            _sf.write('# Compiled\n')
                    else:
                        os.remove(_hf_path)
                        _hv_stripped += 1
        # Move .pyc from __pycache__ to alongside where .py was
        for _hv_root, _hv_dirs, _hv_files in os.walk(_hv_dir, topdown=False):
            if os.path.basename(_hv_root) == '__pycache__':
                for _pcf in os.listdir(_hv_root):
                    if _pcf.endswith('.pyc'):
                        # e.g. module.cpython-312.opt-2.pyc → ../module.pyc
                        _base = _pcf.split('.')[0]
                        _dst_pyc = os.path.join(os.path.dirname(_hv_root), f"{_base}.pyc")
                        if not os.path.exists(_dst_pyc):
                            shutil.move(os.path.join(_hv_root, _pcf), _dst_pyc)
                shutil.rmtree(_hv_root, ignore_errors=True)
        # Clean dist-info (removes direct_url.json, RECORD that leak git URLs)
        for _di in glob.glob(os.path.join(_hv_sp, f"*{_hv_pkg}*.dist-info")):
            for _leak in ("direct_url.json", "RECORD"):
                _lp = os.path.join(_di, _leak)
                if os.path.isfile(_lp):
                    os.remove(_lp)
        if _hv_stripped:
            print(f"Post-build: stripped {_hv_stripped} .py source files from {_hv_pkg}")
    # Also strip embodied-ai dist-info
    for _di in glob.glob(os.path.join(_hv_sp, "*embodied*ai*.dist-info")):
        for _leak in ("direct_url.json", "RECORD"):
            _lp = os.path.join(_di, _leak)
            if os.path.isfile(_lp):
                os.remove(_lp)

# ── Post-build: increase exe stack size ──
# cx_Freeze frozen builds with 15K+ modules cause deep import chains that
# overflow the default 1MB thread stack. Patch the PE header to 8MB.
if 'build' in sys.argv or 'build_exe' in sys.argv:
    _build_dir_pe = os.path.abspath(build_exe_options["build_exe"])
    _exe_pe = os.path.join(_build_dir_pe, "Nunba.exe")
    if os.path.isfile(_exe_pe):
        try:
            import struct as _struct
            with open(_exe_pe, 'rb') as _f:
                _pe_data = bytearray(_f.read())
            _pe_off = _struct.unpack_from('<I', _pe_data, 0x3C)[0]
            _pe_magic = _struct.unpack_from('<H', _pe_data, _pe_off + 0x18)[0]
            if _pe_magic == 0x20B:  # PE32+ (64-bit)
                _stack_off = _pe_off + 0x18 + 0x48
                _fmt = '<Q'
            else:  # PE32 (32-bit)
                _stack_off = _pe_off + 0x18 + 0x44
                _fmt = '<I'
            _old_stack = _struct.unpack_from(_fmt, _pe_data, _stack_off)[0]
            _new_stack = 8 * 1024 * 1024  # 8MB
            _struct.pack_into(_fmt, _pe_data, _stack_off, _new_stack)
            with open(_exe_pe, 'wb') as _f:
                _f.write(_pe_data)
            print(f"Post-build: stack reserve {_old_stack // 1024}KB -> "
                  f"{_new_stack // 1024 // 1024}MB")
        except Exception as _e:
            print(f"WARNING: could not patch stack size: {_e}")

# ── Post-build validation: run Nunba.exe --validate in the frozen environment ──
if 'build' in sys.argv or 'build_exe' in sys.argv:
    import subprocess as _sp
    _build_dir = os.path.abspath(build_exe_options["build_exe"])
    _exe = os.path.join(_build_dir, "Nunba.exe")
    if os.path.isfile(_exe):
        print(f"\n{'='*60}")
        print("POST-BUILD: Running Nunba.exe --validate")
        print(f"{'='*60}")
        try:
            _ret = _sp.run([_exe, "--validate"], capture_output=True, text=True, timeout=300)
        except _sp.TimeoutExpired:
            print("\n*** VALIDATION TIMED OUT after 300s ***")
            print("The frozen exe took too long to validate. Possible causes:")
            print("  - Heavy module imports (LangChain, numpy) slow on cold disk")
            print("  - A module-level import is blocking (network timeout, DB lock)")
            print("  - Antivirus scanning the new exe")
            # Check validate.log even on timeout — partial output may be there
            _val_log_candidates = [
                os.path.join(os.path.expanduser('~'), 'Documents', 'Nunba', 'logs', 'validate.log'),
                os.path.join(_build_dir, 'validate.log'),
            ]
            _val_log = next((p for p in _val_log_candidates if os.path.isfile(p)), None)
            if _val_log:
                print("\n--- validate.log (partial) ---")
                # Windows consoles default to cp1252; validate.log contains
                # Unicode (box-drawing, emoji, CJK from model labels).  Use
                # the same ASCII fallback the success path uses below so a
                # partial log actually prints instead of a UnicodeEncodeError
                # burying the diagnostics.
                _partial_text = open(_val_log, encoding='utf-8').read().strip()
                try:
                    print(_partial_text)
                except UnicodeEncodeError:
                    print(_partial_text.encode('ascii', errors='replace').decode('ascii'))
            print("\nBuild artifacts are still usable — validation is a smoke test only.")
            print("Run manually: build\\Nunba\\Nunba.exe --validate\n")
            # Don't sys.exit(1) — the build itself succeeded; only validation timed out
            _ret = None
        if _ret is not None:
            # Print captured stdout/stderr
            if _ret.stdout:
                print(_ret.stdout)
            if _ret.stderr:
                print(_ret.stderr)
            # Also read validate.log as fallback if stdout/stderr were swallowed
            _val_log_candidates = [
                os.path.join(os.path.expanduser('~'), 'Documents', 'Nunba', 'logs', 'validate.log'),
                os.path.join(_build_dir, 'validate.log'),
            ]
            _val_log = next((p for p in _val_log_candidates if os.path.isfile(p)), None)
            _log_raw = ''
            _log_text = ''

            def _print_unicode_safe(_t):
                # Windows consoles default to cp1252; validate.log carries
                # box-drawing/emoji/CJK.  Fall back to ASCII so diagnostics
                # print instead of dying on UnicodeEncodeError.
                try:
                    print(_t)
                except UnicodeEncodeError:
                    print(_t.encode('ascii', errors='replace').decode('ascii'))

            if _val_log:
                # validate.log is append-only, so echoing the file dumps every
                # build ever run on this machine into the build output — 32
                # sessions / ~4000 lines here, which reads like a retry loop
                # and buries THIS run under days of history.  Same canonical
                # splitter the verdict uses, so the printed text and the
                # pass/fail decision are always about the same session.
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                from _validate_verdict import last_session
                _log_raw = open(_val_log, encoding='utf-8').read()
                _log_text = last_session(_log_raw).strip()
                if _log_text and _log_text not in (_ret.stdout or ''):
                    print("\n--- validate.log (this run) ---")
                    _print_unicode_safe(_log_text)
            if _ret.returncode != 0:
                # Print validate.log unconditionally on failure.  The previous
                # dedup gate (`if _log_text not in stdout`) printed nothing at
                # all when the log was missing, leaving "Fix import errors
                # above" with nothing above it.  Mirrors setup_freeze_mac.py.
                if _log_text:
                    print(f"\n--- validate.log ({_val_log}) ---")
                    _print_unicode_safe(_log_text)
                    print("--- end validate.log ---\n")
                else:
                    print("\n[WARN] validate.log not found at either:")
                    for _c in _val_log_candidates:
                        print(f"  - {_c}")
                    print("  Frozen exe may have crashed before opening the log file.")
                # Win32GUI exes often crash during Python teardown (0xC0000005 = access
                # violation) AFTER validation completes. Check validate.log for actual results.
                # Canonical verdict reader — NOT a substring search.  A log
                # ending "Failed: 8" still contains "Failed: 0" from earlier
                # clean groups, which is how build7 shipped green.
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                from _validate_verdict import validate_log_is_clean
                _log_says_good = bool(_log_text) and validate_log_is_clean(_log_raw)
                if _log_says_good:
                    print(f"\n[INFO] Exe exited with code {_ret.returncode} (teardown crash), "
                          f"but validate.log shows 0 failures — build is good.\n")
                else:
                    print(f"\n*** VALIDATION FAILED (exit {_ret.returncode}) ***")
                    print("Fix import errors above before distributing.\n")
                    sys.exit(1)
            elif _log_text and _log_text not in (_ret.stdout or ''):
                print("\n--- validate.log (from inside frozen exe) ---")
                _print_unicode_safe(_log_text)
            else:
                print("Validation passed.\n")
    else:
        print(f"\n[WARN] {_exe} not found — skipping validation\n")

# After setup, write the DEST hash (not source hash) so the skip check
# works correctly even after post-copy modifications (torch _C/ cleanup, etc.)
if current_python_embed_hash:
    build_dir = build_exe_options["build_exe"]
    dest_embed_path = os.path.join(build_dir, "python-embed")
    if os.path.isdir(dest_embed_path):
        os.makedirs(build_dir, exist_ok=True)
        # Hash the actual dest state (after torch cleanup + orphan removal)
        _final_dest_hash = get_directory_hash(dest_embed_path)
        hash_file = os.path.join(build_dir, "python-embed.hash")
        with open(hash_file, 'w') as f:
            f.write(f"{current_python_embed_hash}\n{_final_dest_hash}")
        print(f"Updated python-embed.hash in {build_dir}")
