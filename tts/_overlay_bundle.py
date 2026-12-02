"""The overlay may not break what the app ships.

Stdlib only, and importing nothing of the app: app.py runs the sweep before
anything else is imported from an overlay, and tts.package_installer (which
imports HARTOS at import time) uses the same helpers for pip's constraints.
"""
import importlib
import logging
import os
import re
import sys
import time

logger = logging.getLogger(__name__)

# Live 28 Nov 2026: one optional setup (crawl4ai) wrote huggingface_hub
# 0.28.1 into the overlay.  The app ships transformers 5.1.0, whose own
# metadata says ``huggingface-hub>=1.3.0,<2.0``.  The overlay copy comes
# first on the path, so ``import transformers`` failed from then on and
# every voice that needs it was left out (Tamil had no voice at all).
# hart-backend's pins did not name huggingface_hub, and the copy itself
# imported fine, so neither guard in tts.package_installer saw it.
#
# One rule, used twice: a copy in an overlay that shadows a shipped
# distribution must satisfy what the other shipped distributions declare
# they need.  At install it is fed to pip as constraints (prevents); at
# start-up a sweep moves aside copies that break it (heals machines that
# are already in this state).


def _dist_key(name: str) -> str:
    return re.sub(r'[-_.]+', '-', name or '').lower()


def _site_dists(site_dir: str) -> dict:
    """``{name key: [(version, dist-info folder), ...]}`` for one
    site-packages folder, read from the folder names alone."""
    found: dict = {}
    try:
        entries = os.listdir(site_dir)
    except OSError:
        return found
    for entry in entries:
        if not entry.lower().endswith('.dist-info'):
            continue
        name, _, version = entry[:-len('.dist-info')].partition('-')
        if name and version:
            found.setdefault(_dist_key(name), []).append((version, entry))
    return found


def _packaging(shipped_site=None):
    """(Requirement, SpecifierSet, Version) or None when no copy imports.

    With ``shipped_site`` (the sweep passes the bundle's site-packages) a
    copy not yet imported is taken from there: the sweep runs before the
    overlays are on the path, and must not judge an overlay with the
    overlay's own ``packaging``.
    """
    added = False
    if (shipped_site and 'packaging' not in sys.modules
            and shipped_site not in sys.path):
        sys.path.insert(0, shipped_site)
        added = True
    try:
        for root in ('packaging', 'pip._vendor.packaging'):
            try:
                req = importlib.import_module(root + '.requirements')
                spec = importlib.import_module(root + '.specifiers')
                ver = importlib.import_module(root + '.version')
                return req.Requirement, spec.SpecifierSet, ver.Version
            except Exception:
                continue
        return None
    finally:
        if added:
            try:
                sys.path.remove(shipped_site)
            except ValueError:
                pass


def _bundle_needs(bundle_sp: str, bundle: dict, skip_from=()) -> dict | None:
    """What the shipped distributions declare they need of each other:
    ``{name key: [(specifier text, 'owner version'), ...]}``.

    Left out, each for a reason:
      * a shipped name with more than one dist-info folder (the build left
        a stale one beside the real one; which is real cannot be told from
        here, so neither speaks);
      * names in ``skip_from`` (an overlay copy or a requested install
        replaces them, so their needs are not the running ones);
      * lines for an extra, lines whose marker is false here, lines with
        no version bound;
      * a bound the shipped copy of that very name does not meet (the
        bundle runs like that today; it is not a truth to enforce).
    None when no ``packaging`` imports: nothing can be judged.

    What this cannot see: a need a library has but does not declare.  A
    bound with no upper limit (``numpy>=1.23``) is met by a numpy 2.x that
    breaks extensions built for 1.x.  Only declared bounds are enforced.
    """
    tools = _packaging(bundle_sp)
    if tools is None:
        return None
    Requirement, _SpecifierSet, Version = tools
    skip = {_dist_key(n) for n in skip_from}
    needs: dict = {}
    stale = 0
    for key, copies in bundle.items():
        if len(copies) != 1:
            stale += 1
            continue
        if key in skip:
            continue
        version, folder = copies[0]
        try:
            with open(os.path.join(bundle_sp, folder, 'METADATA'),
                      encoding='utf-8', errors='replace') as fh:
                lines = [ln[len('Requires-Dist:'):].strip() for ln in fh
                         if ln.startswith('Requires-Dist:')]
        except OSError:
            continue
        for raw in lines:
            try:
                req = Requirement(raw)
                if req.url or not str(req.specifier):
                    continue
                if req.marker is not None and not req.marker.evaluate(
                        {'extra': ''}):
                    continue
                target = _dist_key(req.name)
                shipped = bundle.get(target)
                if shipped and len(shipped) == 1 and not req.specifier.contains(
                        Version(shipped[0][0]), prereleases=True):
                    continue
            except Exception:
                continue
            needs.setdefault(target, []).append(
                (str(req.specifier), f'{key} {version}'))
    if stale:
        logger.debug("bundle needs: %d shipped names have more than one "
                     "dist-info folder and were not read", stale)
    return needs


def _sweep_stamp(listings: list, bundle: dict) -> str:
    """One hash of every overlay's top-level listing and the bundle's
    distributions: what the sweep's verdict depends on."""
    import hashlib
    h = hashlib.sha1()
    for names in listings:
        for name in sorted(names):
            if name.startswith('_quarantine_') or name == _SWEEP_STAMP_FILE:
                continue
            h.update(name.encode('utf-8', 'replace') + b'\0')
        h.update(b'|')
    for key in sorted(bundle):
        h.update(key.encode())
        for version, _folder in sorted(bundle[key]):
            h.update(b'=' + version.encode())
    return h.hexdigest()


_SWEEP_STAMP_FILE = '.bundle_sweep'


def _record_tops(site_dir: str, folder: str) -> set | None:
    """Top-level entries a distribution wrote, from its RECORD; None when
    the RECORD cannot be read."""
    tops = set()
    try:
        with open(os.path.join(site_dir, folder, 'RECORD'),
                  encoding='utf-8', errors='replace') as fh:
            for line in fh:
                first = line.split(',', 1)[0].strip().replace('\\', '/')
                top = first.split('/', 1)[0]
                if (not top or top in ('..', 'bin', 'Scripts', '__pycache__')
                        or top.lower().endswith('.dist-info')):
                    continue
                tops.add(top)
    except OSError:
        return None
    return tops


def _move_aside(site_dir: str, key: str, folders: list, others: dict,
                why: str = '') -> list:
    """Move one overlay distribution (its top-level entries, then its
    dist-info folders) into ``_quarantine_<name>_<stamp>``.  All or nothing:
    a move that fails puts back what already moved.  ``why`` is left beside
    them in WHY.txt (the sweep runs before logging is set up).  Returns what
    moved."""
    tops: set = set()
    for folder in folders:
        got = _record_tops(site_dir, folder)
        if got is None:
            logger.warning("overlay sweep: %s left in place: its file list "
                           "(%s\\RECORD) cannot be read", key, folder)
            return []
        tops |= got
    for other_key, other_folders in others.items():
        if other_key == key:
            continue
        for _v, other_folder in other_folders:
            shared = tops & (_record_tops(site_dir, other_folder) or set())
            if shared:
                logger.warning(
                    "overlay sweep: %s left in place: it shares %s with %s",
                    key, sorted(shared), other_key)
                return []
    stamp = time.strftime('%Y%m%d-%H%M%S')
    qdir = os.path.join(site_dir, f"_quarantine_{key.replace('-', '_')}_{stamp}")
    moved: list = []
    try:
        os.makedirs(qdir, exist_ok=True)
        for entry in sorted(tops) + list(folders):
            src = os.path.join(site_dir, entry)
            if not os.path.exists(src):
                continue
            os.rename(src, os.path.join(qdir, entry))
            moved.append(entry)
    except OSError as exc:
        for entry in reversed(moved):
            try:
                os.rename(os.path.join(qdir, entry),
                          os.path.join(site_dir, entry))
            except OSError:
                logger.error("overlay sweep: %s could not be put back from %s",
                             entry, qdir)
        logger.warning("overlay sweep: %s left in place: a file is in use "
                       "(%s); tried again at the next start", key, exc)
        return []
    if moved and why:
        try:
            with open(os.path.join(qdir, 'WHY.txt'), 'w',
                      encoding='utf-8') as fh:
                fh.write(why + "\n")
        except OSError:
            pass
    return moved


# A build tag that names hardware: the GPU or CPU build of the same release.
_HARDWARE_TAG = re.compile(r'^(cu\d+|rocm[\d.]*|xpu|cpu)$')

# What the sweep said.  It runs before logging is set up (app.py), and a
# windowed build has no stderr, so its lines are kept here and written to
# the log by tts.package_installer when that is imported (drain_report).
_report: list = []


def _say(level: int, message: str) -> None:
    _report.append((level, message))
    logger.log(level, message)


def note(message: str) -> None:
    """Keep one line for the log (app.py: a sweep that raised)."""
    _report.append((logging.WARNING, message))


def drain_report() -> list:
    """``[(level, message), ...]`` said since the last call, and forget them."""
    lines = list(_report)
    del _report[:]
    return lines


def _listing(site_dir: str) -> list:
    try:
        return os.listdir(site_dir)
    except OSError:
        return []


def _replaced_by_an_overlay(bundle_sp: str, bundle: dict, overlays: list,
                            listings: list) -> set:
    """Shipped names some overlay replaces: by a dist-info folder of that
    name, or by holding any top-level entry the shipped copy installs.

    The second half matters: an overlay can hold ``torch/`` with no torch
    dist-info at all (an interrupted pip, a dist-info moved by hand; live on
    the owner's desktop, CUDA torch 2.6.0).  That folder is first on the
    path, so it is the torch that runs, and the shipped torch's needs are
    not the running ones.  All overlays count together: they are one path.
    """
    replaced = set()
    present = set()
    for overlay, names in zip(overlays, listings):
        replaced |= set(overlay)
        present |= {n.lower() for n in names}
    for key, copies in bundle.items():
        if key in replaced or len(copies) != 1:
            continue
        for top in (_record_tops(bundle_sp, copies[0][1]) or ()):
            if top.lower() in present:
                replaced.add(key)
                break
    return replaced


def sweep(bundle_sp, sites) -> list:
    """Move aside overlay copies that break what the app ships.

    For each overlay in ``sites``: a distribution there that the app also
    ships, at another version, is moved into a ``_quarantine_*`` folder when
    a shipped distribution that is still the running one declares a need
    this copy does not meet.  Nothing is deleted.  Not touched: anything the
    app does not ship; a copy that meets every declared need; a copy whose
    build tag names hardware (``+cu124``: the GPU build someone installed on
    purpose).  A shipped distribution any overlay replaces does not speak
    (_replaced_by_an_overlay).

    Cheap when there is nothing to do: the folder listings are hashed and a
    state already judged clean is not judged again.
    Returns the names moved, as ``'name version'``.
    """
    if not bundle_sp:
        return []
    sites = list(dict.fromkeys(sites))
    bundle = _site_dists(bundle_sp)
    overlays = [_site_dists(site) for site in sites]
    work = []
    for site_dir, overlay in zip(sites, overlays):
        differing = sorted(
            k for k in overlay if k in bundle
            and {v for v, _ in overlay[k]} != {v for v, _ in bundle[k]})
        if differing:
            work.append((site_dir, overlay, differing))
    if not work:
        return []
    listings = [_listing(site) for site in sites]
    stamp = _sweep_stamp(listings, bundle)
    pending = []
    for item in work:
        try:
            with open(os.path.join(item[0], _SWEEP_STAMP_FILE),
                      encoding='utf-8') as fh:
                if fh.read().strip() == stamp:
                    continue
        except OSError:
            pass
        pending.append(item)
    if not pending:
        return []
    tools = _packaging(bundle_sp)
    needs = None
    if tools is not None:
        needs = _bundle_needs(
            bundle_sp, bundle,
            skip_from=_replaced_by_an_overlay(bundle_sp, bundle, overlays,
                                              listings))
    if tools is None or needs is None:
        _say(logging.WARNING, "overlay sweep: not run: no 'packaging' imports")
        return []
    _Requirement, SpecifierSet, Version = tools
    moved_names: list = []
    left_broken = False
    for site_dir, overlay, differing in pending:
        for key in differing:
            versions = [v for v, _ in overlay[key]]
            tags = {v.partition('+')[2] for v in versions if '+' in v}
            shipped_tags = {v.partition('+')[2] for v, _ in bundle[key]}
            if any(_HARDWARE_TAG.match(t) and t not in shipped_tags
                   for t in tags):
                _say(logging.INFO,
                     f"overlay sweep: {key} {versions} in {site_dir} kept: "
                     f"a hardware build (the app ships "
                     f"{[v for v, _ in bundle[key]]})")
                continue
            why = None
            for version in versions:
                hit = None
                for spec, owner in needs.get(key, ()):
                    try:
                        if not SpecifierSet(spec).contains(
                                Version(version), prereleases=True):
                            hit = (version, spec, owner)
                            break
                    except Exception:
                        continue
                if hit is None:
                    why = None
                    break                     # one copy meets every need
                why = hit
            if why is None:
                continue
            folders = [f for _, f in overlay[key]]
            said = (f"{key} {why[0]} was moved here from {site_dir}: the "
                    f"app ships {why[2]}, which needs {key}{why[1]}. "
                    f"Nothing was deleted.")
            moved = _move_aside(site_dir, key, folders, overlay, said)
            if moved:
                moved_names.append(f'{key} {why[0]}')
                _say(logging.WARNING, f"overlay sweep: {said} ({moved})")
            else:
                left_broken = True
                _say(logging.WARNING,
                     f"overlay sweep: {key} {why[0]} in {site_dir} breaks "
                     f"{why[2]} (needs {key}{why[1]}) and could not be moved; "
                     f"tried again at the next start")
    if not left_broken:
        stamp = _sweep_stamp([_listing(site) for site in sites], bundle)
        for site_dir, _overlay, _differing in work:
            try:
                with open(os.path.join(site_dir, _SWEEP_STAMP_FILE), 'w',
                          encoding='utf-8') as fh:
                    fh.write(stamp)
            except OSError:
                pass
    if moved_names:
        importlib.invalidate_caches()
    return moved_names
