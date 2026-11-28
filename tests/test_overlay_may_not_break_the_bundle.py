"""An optional install must not break a library the app ships.

Live 28 Nov 2026: the crawl4ai setup wrote huggingface_hub 0.28.1 into the
overlay.  The app ships transformers 5.1.0, which declares
``huggingface-hub>=1.3.0,<2.0``.  The overlay is first on the path, so
``import transformers`` failed and every voice that needs it was left out
(Tamil had none).  hart-backend's pins did not name huggingface_hub and the
overlay copy imported fine, so neither existing guard saw it.

Everything here runs on folders under ``tmp_path``: no pip, no network, no
real overlay, no real bundle.
"""
import os
from unittest.mock import MagicMock, patch

import pytest

from tts import _overlay_bundle as ob
from tts import package_installer as pi


def _dist(site, name, version, requires=(), tops=None, files=True):
    """A fake installed distribution: a package folder and a dist-info."""
    tops = [name.replace('-', '_')] if tops is None else tops
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    meta = [f'Name: {name}', f'Version: {version}']
    meta += [f'Requires-Dist: {r}' for r in requires]
    (info / 'METADATA').write_text('\n'.join(meta) + '\n', encoding='utf-8')
    record = [f'{info.name}/METADATA,,']
    for top in tops:
        if files:
            (site / top).mkdir(exist_ok=True)
            (site / top / '__init__.py').write_text(f'V = "{version}"\n')
        record.append(f'{top}/__init__.py,,')
    (info / 'RECORD').write_text('\n'.join(record) + '\n', encoding='utf-8')
    return info


@pytest.fixture
def sites(tmp_path):
    bundle = tmp_path / 'bundle'
    home = tmp_path / 'home_overlay'
    d_site = tmp_path / 'd_overlay'
    for p in (bundle, home, d_site):
        p.mkdir()
    with patch.object(pi, '_bundle_site', return_value=str(bundle)), \
         patch.object(pi, 'get_user_site_packages', return_value=str(home)), \
         patch.object(pi, '_private_d_drive_sites', return_value=[str(d_site)]):
        yield bundle, home, d_site


def _ship_transformers(bundle):
    _dist(bundle, 'transformers', '5.1.0', requires=[
        'huggingface-hub<2.0,>=1.3.0',
        'tokenizers<=0.23.0,>=0.22.0',
        'packaging>=20.0',
        'requests',
        'torch>=2.4; extra == "torch"',
    ])
    _dist(bundle, 'huggingface_hub', '1.4.1')
    _dist(bundle, 'tokenizers', '0.22.2')
    _dist(bundle, 'packaging', '26.3')


# ── the sweep (heals a machine already in this state) ──────────────────

def test_the_live_case_is_moved_aside_and_nothing_is_deleted(sites):
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(d_site, 'huggingface_hub', '0.28.1')
    _dist(d_site, 'crawl4ai', '0.9.6')

    moved = pi.sweep_overlays_against_bundle()

    assert moved == ['huggingface-hub 0.28.1']
    assert not (d_site / 'huggingface_hub').exists()
    assert not (d_site / 'huggingface_hub-0.28.1.dist-info').exists()
    quarantine = [p for p in d_site.iterdir() if p.name.startswith('_quarantine_')]
    assert len(quarantine) == 1
    assert (quarantine[0] / 'huggingface_hub' / '__init__.py').is_file()
    assert (quarantine[0] / 'huggingface_hub-0.28.1.dist-info').is_dir()
    why = (quarantine[0] / 'WHY.txt').read_text(encoding='utf-8')
    assert 'transformers 5.1.0' in why and '>=1.3.0' in why
    assert (d_site / 'crawl4ai').is_dir(), "what the app does not ship stays"


def test_a_copy_that_meets_every_need_is_left(sites):
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(home, 'packaging', '26.4')         # another version, still >=20.0
    _dist(home, 'tokenizers', '0.23.0')      # the edge of the range

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'packaging').is_dir() and (home / 'tokenizers').is_dir()


def test_a_hardware_build_is_never_swept(sites):
    """CUDA torch shadows the shipped CPU torch on purpose."""
    bundle, home, d_site = sites
    _dist(bundle, 'torch', '2.10.0+cpu')
    _dist(bundle, 'torchvision', '0.25.0', requires=['torch==2.10.0'])
    _dist(home, 'torch', '2.6.0+cu124')

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'torch').is_dir()


def test_a_torch_folder_with_no_dist_info_still_replaces_the_shipped_torch(sites):
    """Review of 6ffab568, live on the owner's desktop: the home overlay
    holds torch/ (CUDA 2.6.0) with no torch dist-info, beside sympy 1.13.1,
    which that torch pins.  The shipped torch 2.10.0 is not the torch that
    runs, so its sympy>=1.13.3 must not move the sympy the running one needs."""
    bundle, home, d_site = sites
    _dist(bundle, 'torch', '2.10.0+cpu', requires=['sympy>=1.13.3'],
          tops=['torch', 'functorch', 'torchgen'])
    _dist(bundle, 'sympy', '1.14.0')
    (home / 'torch').mkdir()
    (home / 'torch' / '__init__.py').write_text('__version__ = "2.6.0+cu124"\n')
    _dist(home, 'sympy', '1.13.1')

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'sympy').is_dir()


def test_the_overlays_are_one_path(sites):
    """The replacing torch in one overlay, the sympy it needs in the other."""
    bundle, home, d_site = sites
    _dist(bundle, 'torch', '2.10.0+cpu', requires=['sympy>=1.13.3'])
    _dist(bundle, 'sympy', '1.14.0')
    (d_site / 'torch').mkdir()
    _dist(home, 'sympy', '1.13.1')

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'sympy').is_dir()


def test_only_a_hardware_tag_is_exempt(sites):
    """+cu124 is a hardware build; +local on a name the app ships untagged
    is judged like any other copy."""
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(home, 'huggingface_hub', '0.28.1+local')

    assert pi.sweep_overlays_against_bundle() == ['huggingface-hub 0.28.1+local']


def test_what_the_sweep_said_is_kept_for_the_log(sites):
    """It runs before logging is set up; the installer module logs it later."""
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(bundle, 'torch', '2.10.0+cpu')
    _dist(home, 'huggingface_hub', '0.28.1')
    _dist(home, 'torch', '2.6.0+cu124')
    ob.drain_report()

    pi.sweep_overlays_against_bundle()
    ob.note('overlay sweep: stopped by X')

    lines = [m for _level, m in ob.drain_report()]
    assert any('huggingface-hub 0.28.1 was moved' in m for m in lines)
    assert any('torch' in m and 'hardware build' in m for m in lines)
    assert lines[-1] == 'overlay sweep: stopped by X'
    assert ob.drain_report() == []


def test_packaging_comes_from_the_shipped_site_when_not_yet_imported(tmp_path, monkeypatch):
    import sys
    shipped = tmp_path / 'shipped'
    for sub in ('requirements', 'specifiers', 'version'):
        (shipped / 'packaging').mkdir(parents=True, exist_ok=True)
        (shipped / 'packaging' / f'{sub}.py').write_text(
            'Requirement = SpecifierSet = Version = "shipped"\n')
    (shipped / 'packaging' / '__init__.py').write_text('')
    for name in [n for n in sys.modules if n == 'packaging' or n.startswith('packaging.')]:
        monkeypatch.delitem(sys.modules, name)
    before = list(sys.path)

    assert ob._packaging(str(shipped)) == ('shipped', 'shipped', 'shipped')
    assert sys.path == before, "the shipped site is not left on the path"
    for name in [n for n in sys.modules if n == 'packaging' or n.startswith('packaging.')]:
        monkeypatch.delitem(sys.modules, name)


def test_a_shadowed_shipped_copy_does_not_speak(sites):
    """torchaudio is replaced in the overlay too, so the shipped
    torchaudio's ``torch==`` is not a need of the running set."""
    bundle, home, d_site = sites
    _dist(bundle, 'filelock', '3.32.3')
    _dist(bundle, 'virtualenv', '21.0', requires=['filelock<4,>=3.12'])
    _dist(home, 'filelock', '4.3.2')
    _dist(home, 'virtualenv', '22.0', requires=['filelock>=4'])

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'filelock').is_dir()


def test_a_shipped_name_with_two_dist_infos_does_not_speak(sites):
    bundle, home, d_site = sites
    _dist(bundle, 'accelerate', '1.15.0', requires=['numpy<2'], files=False)
    _dist(bundle, 'accelerate', '1.16.0', requires=['numpy>=2'])
    _dist(bundle, 'numpy', '2.1.0')
    _dist(home, 'numpy', '2.2.0')

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'numpy').is_dir()


def test_a_bound_the_bundle_itself_does_not_meet_is_not_enforced(sites):
    bundle, home, d_site = sites
    _dist(bundle, 'oldlib', '1.0', requires=['idna<3'])
    _dist(bundle, 'idna', '3.10')            # the bundle already runs like this
    _dist(home, 'idna', '3.20')

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'idna').is_dir()


def test_one_good_copy_among_two_dist_infos_keeps_the_name(sites):
    """Two dist-info folders in the overlay: which one is real cannot be
    told, so the name moves only when every one of them breaks a need."""
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(home, 'tokenizers', '0.23.3', files=False)
    _dist(home, 'tokenizers', '0.22.5')

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'tokenizers').is_dir()


def test_a_folder_shared_with_another_overlay_distribution_stays(sites):
    bundle, home, d_site = sites
    _dist(bundle, 'app-lib', '1.0', requires=['google-auth>=3'])
    _dist(bundle, 'google-auth', '3.1', tops=['google'])
    _dist(home, 'google-auth', '2.0', tops=['google'])
    _dist(home, 'google-other', '1.0', tops=['google'])

    assert pi.sweep_overlays_against_bundle() == []
    assert (home / 'google').is_dir()
    assert (home / 'google_auth-2.0.dist-info').is_dir()


def test_a_failed_move_puts_everything_back(sites):
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(home, 'huggingface_hub', '0.28.1')
    real_rename = os.rename

    def rename(src, dst):
        if src.endswith('.dist-info'):
            raise PermissionError('in use')
        return real_rename(src, dst)

    with patch.object(pi.os, 'rename', side_effect=rename):
        assert pi.sweep_overlays_against_bundle() == []

    assert (home / 'huggingface_hub' / '__init__.py').is_file()
    assert (home / 'huggingface_hub-0.28.1.dist-info').is_dir()
    assert not (home / ob._SWEEP_STAMP_FILE).exists(), (
        "a sweep that left a broken copy must run again at the next start")


def test_the_sweep_is_idempotent_and_a_clean_listing_is_not_judged_twice(sites):
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(home, 'huggingface_hub', '0.28.1')
    _dist(home, 'packaging', '26.4')

    assert pi.sweep_overlays_against_bundle() == ['huggingface-hub 0.28.1']
    assert (home / ob._SWEEP_STAMP_FILE).is_file()
    with patch.object(ob, '_bundle_needs',
                      side_effect=AssertionError('judged twice')):
        assert pi.sweep_overlays_against_bundle() == []
    # a new copy changes the listing, so it is judged again
    _dist(home, 'tokenizers', '0.23.3')
    assert pi.sweep_overlays_against_bundle() == ['tokenizers 0.23.3']


def test_an_unreadable_dist_info_does_not_stop_the_sweep(sites):
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    (bundle / 'broken-1.0.dist-info').mkdir()          # no METADATA at all
    info = _dist(home, 'tokenizers', '0.23.3')
    (info / 'RECORD').unlink()                         # cannot tell its files
    _dist(home, 'huggingface_hub', '0.28.1')

    assert pi.sweep_overlays_against_bundle() == ['huggingface-hub 0.28.1']
    assert (home / 'tokenizers').is_dir(), "left in place, not half moved"


def test_outside_a_frozen_build_nothing_is_swept(tmp_path):
    """A developer's tree is not a bundle."""
    with patch.object(pi.sys, 'frozen', False, create=True), \
         patch.object(pi, 'get_user_site_packages',
                      side_effect=AssertionError('overlay read')):
        assert pi._bundle_site() is None
        assert pi.sweep_overlays_against_bundle() == []


def test_the_sweep_module_imports_nothing_of_the_app():
    """app.py runs it before anything is imported from an overlay; the
    installer module imports HARTOS when it is imported, so the sweep must
    not live behind it."""
    import ast
    tree = ast.parse(open(ob.__file__, encoding='utf-8').read())
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split('.')[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            roots.add((node.module or '').split('.')[0])
    assert roots <= {'importlib', 'logging', 'os', 're', 'sys', 'time', 'hashlib'}
    app_src = open(os.path.join(os.path.dirname(os.path.dirname(ob.__file__)),
                                'app.py'), encoding='utf-8').read()
    assert 'from tts import _overlay_bundle as _ob' in app_src
    assert '_ob.sweep(' in app_src
    assert 'from tts.package_installer import' not in app_src.split('_ob.sweep(')[0][-1500:]


# ── the constraints file (prevents it at install) ──────────────────────

def _constraints(tmp_path, requested=()):
    from importlib import metadata as md
    with patch.object(md, 'distribution',
                      side_effect=md.PackageNotFoundError('hart-backend')):
        path = pi._write_hart_constraints(str(tmp_path / 'out'), requested)
    return open(path, encoding='utf-8').read() if path else ''


def test_the_constraints_carry_what_the_shipped_libraries_need(sites, tmp_path):
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(home, 'overlay-only', '9.9', requires=['huggingface-hub<0.29'])

    body = _constraints(tmp_path)

    assert 'huggingface-hub<2.0,>=1.3.0' in body
    assert 'tokenizers<=0.23.0,>=0.22.0' in body
    assert 'requests' not in body, "no bound, nothing to constrain"
    assert 'torch' not in body, "a line for an extra is not a need"
    assert '<0.29' not in body, "an overlay's own wishes are never read"


def test_an_install_that_asks_for_a_name_is_not_held_to_it(sites, tmp_path):
    """The GPU torch install asks for torch and torchaudio by name."""
    bundle, home, d_site = sites
    _dist(bundle, 'torch', '2.10.0+cpu', requires=['sympy>=1.13.3'])
    _dist(bundle, 'sympy', '1.14.0')
    _dist(bundle, 'torchvision', '0.25.0', requires=['torch==2.10.0'])
    _ship_transformers(bundle)

    body = _constraints(tmp_path, requested=['torch', 'torchaudio'])

    assert 'torch==' not in body, "no bound ON the name it replaces"
    assert 'sympy' not in body, "no bound declared BY the copy it replaces"
    assert 'huggingface-hub<2.0,>=1.3.0' in body, "the rest still holds"
    assert 'torch==2.10.0' in _constraints(tmp_path)


def test_hart_backend_pins_are_still_written_first(sites, tmp_path):
    from importlib import metadata as md
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    dist = MagicMock()
    dist.requires = ['numpy<2.0.0,>=1.25.0']
    with patch.object(md, 'distribution', return_value=dist):
        path = pi._write_hart_constraints(str(tmp_path / 'out'))
    lines = [ln for ln in open(path, encoding='utf-8').read().splitlines()
             if ln and not ln.startswith('#')]
    assert lines[0] == 'numpy<2.0.0,>=1.25.0'
    assert 'huggingface-hub<2.0,>=1.3.0' in lines


def test_with_no_bundle_the_file_is_as_before(tmp_path):
    from importlib import metadata as md
    dist = MagicMock()
    dist.requires = ['numpy<2.0.0']
    with patch.object(pi, '_bundle_site', return_value=None), \
         patch.object(md, 'distribution', return_value=dist):
        path = pi._write_hart_constraints(str(tmp_path))
    lines = [ln for ln in open(path, encoding='utf-8').read().splitlines()
             if ln and not ln.startswith('#')]
    assert lines == ['numpy<2.0.0']


# ── requested specs the bundle contradicts ─────────────────────────────

def _pip_cmd(args, tmp_path):
    captured = {}

    def fake_popen(cmd, **kwargs):
        captured['cmd'] = list(cmd)
        proc = MagicMock()
        proc.stdout = iter([])
        proc.poll.return_value = 0
        proc.returncode = 0
        proc.wait.return_value = 0
        return proc

    with patch.object(pi.subprocess, 'Popen', side_effect=fake_popen), \
         patch.object(pi, 'get_embed_python', return_value='python.exe'), \
         patch.object(pi, '_verify_user_site_imports', return_value=(True, [])):
        result = pi._run_pip(args)
    return captured.get('cmd'), result


def test_a_range_that_excludes_the_shipped_copy_is_left_out(sites, tmp_path):
    bundle, home, d_site = sites
    _ship_transformers(bundle)

    cmd, _ = _pip_cmd(['install', 'huggingface_hub>=0.27.0,<0.29.0',
                       'soundfile'], tmp_path)

    assert 'soundfile' in cmd
    assert not any(a.startswith('huggingface_hub') for a in cmd)


def test_when_every_spec_is_left_out_pip_is_not_run(sites, tmp_path):
    bundle, home, d_site = sites
    _ship_transformers(bundle)

    cmd, (ok, msg) = _pip_cmd(['install', 'huggingface_hub>=0.27.0,<0.29.0'],
                              tmp_path)

    assert cmd is None and ok is True
    assert 'already ships' in msg


def test_a_bare_name_and_a_range_the_shipped_copy_meets_are_kept(sites, tmp_path):
    bundle, home, d_site = sites
    _ship_transformers(bundle)
    _dist(bundle, 'torch', '2.10.0+cpu')

    cmd, _ = _pip_cmd(['install', 'torch', 'torchaudio', 'tokenizers>=0.22',
                       '--index-url', 'https://example.invalid/whl/cu124'],
                      tmp_path)

    for kept in ('torch', 'torchaudio', 'tokenizers>=0.22'):
        assert kept in cmd


def test_requested_names_skip_option_values():
    assert pi._requested_names(
        ['install', '-U', 'ctranslate2', 'nvidia-cudnn-cu12==9.*',
         '--index-url', 'https://x/whl', '--target', r'D:\x\site-packages',
         '--no-deps']) == ['ctranslate2', 'nvidia-cudnn-cu12']
