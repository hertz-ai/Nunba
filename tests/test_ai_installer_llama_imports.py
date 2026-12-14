"""
test_ai_installer_llama_imports.py - desktop/ai_installer.py reaches llama/ the
way the bundle can.

Live failure (installed build, 2026-10-28): ``Nunba.exe --install-ai`` ended
``llama: FAILED`` in about a second.  ai_installer imported ``llama_config`` /
``llama_installer`` as TOP-LEVEL modules, but the bundle only has
``lib/llama/llama_config.pyc`` and puts the app dir, ``lib`` and ``lib_src`` on
sys.path (app.py), never ``lib/llama``.  ``find_spec('llama_config')`` on those
paths is None, so install_llama hit ImportError before its first progress line,
and the endpoint scan and detect_gpu's backend probe failed the same silent way.

main ef4d47f0 took every one of those imports onto the package path; the guard
below keeps a bare one from coming back.  Whether install_llama reaches the
app's first-run setup is
tests/test_the_setup_wizard_installs_the_configured_model.py's to check: since
main 3053ccd3, install_llama() takes no arguments and calls
llama_config.initialize_llama_on_first_run.
"""

import ast
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

AI_INSTALLER = os.path.join(PROJECT_ROOT, "desktop", "ai_installer.py")
_BARE_LLAMA_MODULES = {"llama_config", "llama_installer"}


def _imported_modules(path):
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            yield node.lineno, node.module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name


def test_no_top_level_llama_imports():
    """Every llama import goes through the ``llama`` package, as app.py and
    main.py do — a bare name does not exist in the frozen bundle."""
    bare = [(line, mod) for line, mod in _imported_modules(AI_INSTALLER) if mod in _BARE_LLAMA_MODULES]
    assert not bare, f"bare llama imports in ai_installer.py: {bare}"
