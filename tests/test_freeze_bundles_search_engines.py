"""The frozen app can search the web: ddgs ships with its engines.

WHAT WENT WRONG (owner's desktop, build 75, 16 Nov 2026)
  HARTOS's keyless web search (hartos/helper.py _keyless_serp, tier A) uses
  ddgs.  ddgs/engines/__init__.py finds its engines at run time with
  pkgutil.iter_modules + importlib.import_module, which cx_Freeze's tracer
  cannot follow, so the traced copy in build/Nunba/lib/ddgs/engines/ held
  __init__.pyc and no engine.  Nunba.exe resolves lib/ first, so ENGINES
  was empty and every search raised KeyError 'text', which the search
  swallowed; the two scrape tiers behind it were blocked (captcha, 403), and
  every research turn on the desktop came back with no results.  The same
  ddgs from python-embed's full copy returned 3 rows from yahoo.

THE RULE
  Every freeze script names ddgs as a whole package (packages[] on Windows,
  the optional-package list where a platform has one), and a built bundle's
  lib/ddgs/engines holds the engine modules.  The same holds for chardet
  (crawl4ai's page reads), whose misses are named at its tests below.

    python -m pytest tests/test_freeze_bundles_search_engines.py -q
"""
import ast
import os

import pytest

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
_SCRIPTS = os.path.join(_REPO, 'scripts')
FREEZE_SCRIPTS = ('setup_freeze_nunba.py', 'setup_freeze_linux.py',
                  'setup_freeze_mac.py')
_ENGINES = os.path.join(_REPO, 'build', 'Nunba', 'lib', 'ddgs', 'engines')


def _named_packages(script):
    """Every string in build_exe_options['packages'] and _optional_packages."""
    path = os.path.join(_SCRIPTS, script)
    with open(path, encoding='utf-8') as fh:
        tree = ast.parse(fh.read(), filename=path)
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name):
            continue
        lists = []
        if target.id == '_optional_packages' and isinstance(node.value, ast.List):
            lists.append(node.value)
        if target.id == 'build_exe_options' and isinstance(node.value, ast.Dict):
            for key, value in zip(node.value.keys, node.value.values):
                if (isinstance(key, ast.Constant) and key.value == 'packages'
                        and isinstance(value, ast.List)):
                    lists.append(value)
        for lst in lists:
            names.update(e.value for e in lst.elts
                         if isinstance(e, ast.Constant) and isinstance(e.value, str))
    return names


@pytest.mark.parametrize('script', FREEZE_SCRIPTS)
def test_every_freeze_script_bundles_ddgs_whole(script):
    assert 'ddgs' in _named_packages(script), (
        f"scripts/{script} does not name 'ddgs' as a package: the tracer "
        "drops its engines (found by pkgutil at run time) and every keyless "
        "web search in the frozen app fails")


@pytest.mark.skipif(not os.path.isdir(_ENGINES),
                    reason='no frozen bundle with ddgs at build/Nunba')
def test_a_built_bundle_carries_the_search_engines():
    modules = {os.path.splitext(n)[0] for n in os.listdir(_ENGINES)
               if n.endswith(('.py', '.pyc')) and not n.startswith('__init__')}
    assert {'yahoo', 'duckduckgo', 'brave'} <= modules, (
        f"build/Nunba/lib/ddgs/engines holds {sorted(modules) or 'no engine'}: "
        "ENGINES is empty in Nunba.exe and every search fails")


# chardet, the same class of miss (installed build #49, 14 Dec 2026).
# crawl4ai never imported in the frozen app: "No module named
# 'chardet.pipeline.binary'", so every page read fell back to the plain
# reader.  chardet 7 is mypyc-compiled; its orchestrator .pyd imports
# chardet.pipeline.binary and .bom, two plain modules, and the tracer reads
# imports in Python source, not inside a .pyd.  The traced copy in lib/ had
# 13 of the 15 pipeline modules, and lib/ is first on the path.

_CHARDET_PIPELINE = os.path.join(_REPO, 'build', 'Nunba', 'lib', 'chardet', 'pipeline')


@pytest.mark.parametrize('script', FREEZE_SCRIPTS)
def test_every_freeze_script_bundles_chardet_whole(script):
    assert 'chardet' in _named_packages(script), (
        f"scripts/{script} does not name 'chardet' as a package: the tracer "
        "drops the modules its compiled orchestrator imports, and crawl4ai "
        "cannot import in the frozen app")


@pytest.mark.skipif(not os.path.isdir(_CHARDET_PIPELINE),
                    reason='no frozen bundle with chardet at build/Nunba')
def test_a_built_bundle_carries_the_modules_chardet_s_orchestrator_imports():
    modules = {n.split('.')[0] for n in os.listdir(_CHARDET_PIPELINE)}
    assert {'binary', 'bom'} <= modules, (
        f"build/Nunba/lib/chardet/pipeline lacks {sorted({'binary', 'bom'} - modules)}: "
        "crawl4ai cannot import in Nunba.exe and every page read is the plain reader's")


# rich, the next miss behind chardet (installed build #52, 15 Dec 2026).
# With chardet whole, crawl4ai got one import further and stopped at "No
# module named 'rich.layout'": crawl4ai imports rich.layout from a place the
# tracer did not follow, so the traced copy in lib/ had 74 of rich's 100
# modules and no layout, and lib/ is ahead of the full copy on the path.
# Every page read still fell back to the plain reader.  The app's own
# crawl4ai setup (HARTOS runtime_manager._pip_import_error) is what imports
# crawl4ai in the running app and reports the reason; these pin the bundle.

_RICH = os.path.join(_REPO, 'build', 'Nunba', 'lib', 'rich')


@pytest.mark.parametrize('script', FREEZE_SCRIPTS)
def test_every_freeze_script_bundles_rich_whole(script):
    assert 'rich' in _named_packages(script), (
        f"scripts/{script} does not name 'rich' as a package: the tracer "
        "drops rich.layout, and crawl4ai cannot import in the frozen app")


@pytest.mark.skipif(not os.path.isdir(_RICH),
                    reason='no frozen bundle with rich at build/Nunba')
def test_a_built_bundle_carries_the_rich_module_crawl4ai_imports():
    modules = {n.split('.')[0] for n in os.listdir(_RICH)}
    assert 'layout' in modules, (
        "build/Nunba/lib/rich has no layout module: crawl4ai cannot import "
        "in Nunba.exe and every page read is the plain reader's")
