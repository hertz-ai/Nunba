"""app.py carries no GPT2 pre-bind of its own: HARTOS's load hook does it.

Three copies of one workaround (bind transformers.GPT2TokenizerFast before
langchain_core's lazy lookup can recurse) drifted: app.py's frozen-macOS copy
had no transformers-5 branch.  HARTOS's core._transformers_lazy_guard is the
one implementation: importing core arms a hook on sys.meta_path that binds the
name when transformers loads (HARTOS 5d5c17dda, and #174 for transformers 5).
app.py imports core before transformers loads, so a call here would only
repeat what the hook did (review of #52, item 3).

Source guards: the block only ran in a frozen macOS build.  The hook's
behaviour is tested in HARTOS (tests/unit/test_gpt2_bind_on_transformers5.py,
tests/unit/test_transformers_guard_installs_when_it_loads.py).
"""

import ast
import os

APP_PY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app.py')

with open(APP_PY, encoding='utf-8') as _f:
    SRC = _f.read()
TREE = ast.parse(SRC, APP_PY)


def _imports_from(module):
    return [n.lineno for n in ast.walk(TREE)
            if isinstance(n, ast.ImportFrom) and n.module == module]


def test_source_guard_app_imports_no_gpt2_tokenizer_itself():
    lines = _imports_from('transformers.models.gpt2.tokenization_gpt2_fast')
    assert lines == [], (
        f"app.py imports the fast GPT2 tokenizer itself at line(s) {lines}; "
        "HARTOS's load hook binds it (core._transformers_lazy_guard)")


def test_source_guard_app_runs_no_second_gpt2_bind():
    """One path: app.py neither calls HARTOS's bind nor writes the name."""
    lines = _imports_from('core._transformers_lazy_guard')
    assert lines == [], (
        f"app.py imports the guard module at line(s) {lines}; importing core "
        "already arms the hook that binds GPT2TokenizerFast")
    writes = [n.lineno for n in ast.walk(TREE)
              if isinstance(n, ast.Constant) and n.value == 'GPT2TokenizerFast']
    assert writes == [], f"app.py names 'GPT2TokenizerFast' at line(s) {writes}"
