"""The HevolveAI Cython early-out skips the rebuild only for current .pyd.

scripts/rebuild_python_embed._rebuild_hevolveai_cython used to skip the
rebuild whenever every .pyd in the HevolveAI checkout matched the target
ABI.  It never asked whether the source had changed since they were built.
Measured 2026-12-03 (board NOTE 17:58:51Z): the checkout held 149 cp312
.pyd from 2026-08-29, so the build pip-installed those, stripped the .py,
and shipped the 08-29 HevolveAI.  learning/reality_discriminator.py
(added 09-24) had no .pyd at all, so it shipped absent.

Each test builds a checkout the way a finished setup_cython.py build leaves
it (a .py and a fake .pyd per module, plus the provenance record of the
source each .pyd was built from), then stops the rebuild at its first step
(_find_matching_host_python) so nothing is compiled.  The checkout's
setup_cython.py is HevolveAI's real one: its compile list and its freshness
rule are what is under test.
"""
import hashlib
import json
import os
import shutil
import sys
import time
from unittest.mock import patch

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from scripts import rebuild_python_embed as rpe  # noqa: E402

REAL_SETUP_CYTHON = os.path.join(rpe.HEVOLVEAI_SRC, "setup_cython.py")

pytestmark = pytest.mark.skipif(
    not os.path.isfile(REAL_SETUP_CYTHON),
    reason="needs the HevolveAI checkout's setup_cython.py, whose compile "
           "list and freshness rule the early-out uses")

TAG = "cp312"
SUFFIX = f".{TAG}-win_amd64.pyd"
COMPILED = [
    "__init__.py",
    "embodied_ai/__init__.py",
    "embodied_ai/learning/__init__.py",
    "embodied_ai/learning/temporal_coherence.py",
    "embodied_ai/utils/__init__.py",
    "embodied_ai/utils/visual_encoding.py",
]


class _RebuildStarted(Exception):
    """Raised where the real rebuild would look for a build interpreter."""


def _checkout(root, abi=TAG):
    """A HevolveAI checkout right after setup_cython.py built it for `abi`."""
    src = root / "src"
    shutil.copyfile(REAL_SETUP_CYTHON, root / "setup_cython.py")
    records = {}
    for rel in COMPILED:
        py = src / "hevolveai" / rel
        py.parent.mkdir(parents=True, exist_ok=True)
        py.write_text(f"# {rel}\nVALUE = 1\n", encoding="utf-8")
        pyd = py.with_name(f"{py.stem}.{abi}-win_amd64.pyd")
        pyd.write_bytes(b"MZ not a real extension")
        records[pyd.relative_to(src).as_posix()] = hashlib.sha256(
            py.read_bytes()).hexdigest()
    # setup_cython.py never compiles tests/, so this module has no .pyd and
    # must not count against freshness.
    test_mod = src / "hevolveai" / "tests" / "test_learning.py"
    test_mod.parent.mkdir(parents=True)
    test_mod.write_text("def test_x():\n    pass\n", encoding="utf-8")
    manifest = root / ".pyd_provenance" / f"{abi}-win_amd64.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps(records), encoding="utf-8")
    return src / "hevolveai"


def _rebuilds(root):
    """Run the early-out decision on `root`; True if it went on to rebuild."""
    with patch.object(rpe, "_query_embed_abi_tag", return_value=TAG), \
            patch.object(rpe, "_find_matching_host_python",
                         side_effect=_RebuildStarted) as find_host:
        try:
            rpe._rebuild_hevolveai_cython("python-embed/python.exe", str(root))
        except _RebuildStarted:
            return True
    assert not find_host.called
    return False


def test_a_all_fresh_skips_the_rebuild(tmp_path, capsys):
    _checkout(tmp_path)

    assert _rebuilds(tmp_path) is False
    out = capsys.readouterr().out
    assert (f"All {len(COMPILED)} compiled HevolveAI modules have a {SUFFIX} "
            f"built from the source on disk; skipping rebuild") in out


def test_b_a_py_edited_after_its_pyd_was_built_rebuilds(tmp_path, capsys):
    pkg = _checkout(tmp_path)
    py = pkg / "embodied_ai" / "learning" / "temporal_coherence.py"
    py.write_text("# edited after the build\nVALUE = 2\n", encoding="utf-8")
    later = time.time() + 60
    os.utime(py, (later, later))  # and newer than its .pyd, as a real edit is

    assert _rebuilds(tmp_path) is True
    out = capsys.readouterr().out
    assert "0 of 6 modules have no" in out
    assert "1 .pyd not proven built from the source on disk" in out
    assert "temporal_coherence" in out
    assert "; rebuilding" in out


def test_c_a_compiled_module_with_no_pyd_rebuilds(tmp_path, capsys):
    """The reality_discriminator case: added after the last build."""
    pkg = _checkout(tmp_path)
    (pkg / "embodied_ai" / "learning" / "reality_discriminator.py").write_text(
        "class RealityDiscriminator:\n    pass\n", encoding="utf-8")

    assert _rebuilds(tmp_path) is True
    out = capsys.readouterr().out
    assert (f"1 of 7 modules have no {SUFFIX}, 0 .pyd not proven built from "
            f"the source on disk (first: hevolveai/embodied_ai/learning/"
            f"reality_discriminator.py has no {SUFFIX}); rebuilding") in out


@pytest.mark.parametrize("case", ["all_other_abi", "one_other_abi_straggler"])
def test_d_wrong_abi_rebuilds_as_before(tmp_path, case):
    if case == "all_other_abi":
        _checkout(tmp_path, abi="cp310")
    else:
        pkg = _checkout(tmp_path)
        (pkg / "embodied_ai" / "utils" /
         "visual_encoding.cp311-win_amd64.pyd").write_bytes(b"MZ")

    assert _rebuilds(tmp_path) is True


def test_e_a_checkout_whose_setup_cython_cannot_load_rebuilds(tmp_path, capsys):
    """No compile list and no freshness rule: nothing proves the .pyd current."""
    _checkout(tmp_path)
    os.remove(tmp_path / "setup_cython.py")

    assert _rebuilds(tmp_path) is True
    out = capsys.readouterr().out
    assert f"cannot prove the {SUFFIX} files fresh" in out
    assert "; rebuilding" in out
