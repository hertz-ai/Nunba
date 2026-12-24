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

Once the scan can run, it must not adopt Nunba's OWN llama-server as an
"external LLM" (use_external_llm=True pointing at :8080 suppresses the local
install, the regression llama_config.scan_openai_compatible_ports documents).
That order (a local binary first, else scan, then adopt) is
llama_config.adopt_existing_llm, shared with initialize_llama_on_first_run and
tested on the real helper in test_llama_config.py (TestAdoptExistingLlm).
Here: install_all asks it with the app's own folders (LlamaInstaller(), as
install_llama and get_status use since 3053ccd3), and acts on its answer.
"""

import ast
import os
import sys
import tempfile
import types
from unittest.mock import MagicMock, patch

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

AI_INSTALLER = os.path.join(PROJECT_ROOT, "desktop", "ai_installer.py")
_BARE_LLAMA_MODULES = {"llama_config", "llama_installer"}
_NO_GPU = {"available": False, "type": "none", "name": None, "vram_gb": 0}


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


def _installer(tmpdir):
    from desktop.ai_installer import AIInstaller

    with patch("desktop.ai_installer.detect_gpu", return_value=dict(_NO_GPU)):
        return AIInstaller(base_dir=tmpdir, progress_callback=lambda m, p: None)


_LOCAL_AI = {
    "name": "LocalAI",
    "base_url": "http://localhost:8080",
    "completions": "http://localhost:8080/v1/completions",
    "type": "openai",
}


def _fake_llama_config(answer):
    """Stand-in for llama.llama_config: the real one imports HARTOS core and,
    through it, transformers — minutes on a loaded box, and not what is under
    test here.  ``answer`` is what adopt_existing_llm finds."""
    mod = types.ModuleType("llama.llama_config")
    mod.adopt_existing_llm = MagicMock(return_value=answer)
    return mod


def _run_install_all(tmpdir, answer):
    installer = _installer(tmpdir)
    cfg = _fake_llama_config(answer)
    with (
        patch.object(installer, "install_llama", return_value=(True, "installed")) as install_llama,
        patch.dict("sys.modules", {"llama.llama_config": cfg, "integrations.service_tools.whisper_tool": None}),
    ):
        ok, results = installer.install_all(skip_tts=True)
    return installer, ok, results, cfg.adopt_existing_llm, install_llama


def test_install_all_asks_the_shared_order_with_the_apps_own_folders():
    """Not the wizard's base_dir folders: the app's, where install_llama's
    first-run setup installs and get_status looks (review of #86, 11 Dec)."""
    from llama.llama_installer import LlamaInstaller

    with tempfile.TemporaryDirectory() as tmpdir:
        installer, _ok, _results, adopt, _install = _run_install_all(tmpdir, answer=(None, None))
    adopt.assert_called_once()
    (asked_with,) = adopt.call_args.args
    assert isinstance(asked_with, LlamaInstaller)
    app_folders = LlamaInstaller()
    assert asked_with.install_dir == app_folders.install_dir
    assert asked_with.models_dir == app_folders.models_dir
    assert asked_with.install_dir != installer.llama_dir


def test_local_binary_means_the_local_install_proceeds():
    """With a local llama-server binary adopt_existing_llm scans nothing;
    install_all installs as usual."""
    with tempfile.TemporaryDirectory() as tmpdir:
        _installer_, ok, results, _adopt, install_llama = _run_install_all(
            tmpdir, answer=(os.path.join(tmpdir, "llama-server.exe"), None)
        )
    assert ok
    install_llama.assert_called_once()
    assert results["external_llm"] is None
    assert results["components"]["llama"] == {"success": True, "message": "installed"}


def test_an_adopted_external_llm_skips_the_local_install():
    """No local install: a running Ollama/LM Studio is still found and used."""
    with tempfile.TemporaryDirectory() as tmpdir:
        _installer_, ok, results, _adopt, install_llama = _run_install_all(tmpdir, answer=(None, _LOCAL_AI))
    assert ok
    install_llama.assert_not_called()
    assert results["external_llm"]["name"] == "LocalAI"
    assert results["components"]["llama"]["skipped"] is True


def test_source_guard_install_all_keeps_no_copy_of_the_order():
    """The binary-then-scan order is llama_config.adopt_existing_llm's alone
    (review of #86): ai_installer.py imports neither scan."""
    imported = {
        alias.name
        for node in ast.walk(ast.parse(open(AI_INSTALLER, encoding="utf-8").read()))
        if isinstance(node, ast.ImportFrom) and node.module == "llama.llama_config"
        for alias in node.names
    }
    assert "adopt_existing_llm" in imported
    assert not imported & {"scan_existing_llm_endpoints", "scan_openai_compatible_ports", "LlamaConfig"}
