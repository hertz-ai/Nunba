"""The frozen bundle ships chardet whole.

What broke (installed build #49, 2026-12-14 09:13 IST): crawl4ai never
imported, "No module named 'chardet.pipeline.binary'", so every page read
fell back to the plain reader.  chardet 7 is mypyc-compiled: its
orchestrator .pyd imports chardet.pipeline.binary and .bom, two plain
modules.  cx_Freeze traces imports in Python source, not inside a .pyd, so
the copy it put in lib/ had 13 of the 15 pipeline modules, and lib/ is first
on the path.

A package named in the freeze script's package lists is copied whole
(charset_normalizer is there for the same reason), so chardet is named.
"""
import ast
import os

FREEZE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      'scripts', 'setup_freeze_nunba.py')


def whole_packages(source):
    """Every package the freeze script names to be copied whole: the strings
    of build_exe_options["packages"] and of _optional_packages."""
    named = set()
    for node in ast.walk(ast.parse(source)):
        lists = []
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == '_optional_packages'
                for t in node.targets):
            lists.append(node.value)
        if isinstance(node, ast.Dict):
            lists.extend(v for k, v in zip(node.keys, node.values)
                         if isinstance(k, ast.Constant) and k.value == 'packages')
        for value in lists:
            named.update(e.value for e in ast.walk(value)
                         if isinstance(e, ast.Constant) and isinstance(e.value, str))
    return named


def test_chardet_is_copied_whole():
    with open(FREEZE, encoding='utf-8') as f:
        named = whole_packages(f.read())
    assert 'charset_normalizer' in named, 'the reader no longer finds the package lists'
    assert 'chardet' in named, (
        'chardet is traced, not copied whole: its mypyc .pyd imports '
        'chardet.pipeline.binary and .bom, which the tracer cannot see')
