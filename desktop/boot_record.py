"""boot_record — one durable line per boot, for decisions you must be able
to read back HOURS later.

WHY THIS EXISTS, measured 2026-09-21.  The floating companion window does
not exist in the running app.  Every other explanation was eliminated: the
creation kwargs are accepted, an isolated process creates both windows with
those exact kwargs (with the same browser backend and the same real URLs),
the historical colour bug is absent from the installed bytecode, the
geometry puts it on screen, nothing before the call can raise, the route
serves, the block is unconditional, and the handler does log.

The one line that would say WHY went to ``frozen_debug.log``, which rotates
at about 21 MB keeping a single ``.old`` generation -- roughly 15 to 80
minutes under load, against an app that had been up nine hours.  So the
answer existed, briefly, and was gone before anyone asked the question.  The
other long-retention log (``agent_system.log``) carries HARTOS agent
activity and never sees the window setup at all.

A boot decision is not chatter.  It is answered once, it explains the shape
of the whole session, and it is asked about long afterwards -- so it belongs
in a file that does not rotate, one line per boot, greppable by a person.
That is what this writes.

DESIGN
------
Append-only JSONL under ``~/Documents/Nunba/logs/boot_record.jsonl``, beside
the logs people already look in.  One line per event, each carrying its own
timestamp, so a reader can see the last N boots at a glance and diff a boot
that worked against one that did not.

Never fatal.  Boot must not fail because a record could not be written; a
write error degrades to a debug line and the caller continues.  That is the
same never-fail floor the rest of the boot path keeps, and the reason every
call here is best-effort.

Bounded.  The file is trimmed to the most recent ``MAX_LINES`` so it cannot
grow without limit on a machine that boots often, while still holding far
more history than a rotating debug log.

WHICH BUILD BOOTED
------------------
``build_identity`` is the one reader of the commits a build came from, and
``record_build_identity`` names them once per boot.  Owner 10-03: a 17:53
boot answered a 'hi' that the 20:08 boot of the next install did not, and
no log said which Nunba or HARTOS commit either build was made from.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Kept small enough to read by eye, large enough to span weeks of boots.
MAX_LINES = 500

_FILENAME = 'boot_record.jsonl'


def record_path() -> Path:
    """Where the record lives: in the one log folder, beside the logs people
    already open.  It asks the resolver every other log asks
    (platform_utils.get_log_dir, HARTOS core.platform_paths behind it), so
    the installed build keeps ``~/Documents/Nunba/logs``, a run from source
    writes its own folder, and NUNBA_LOG_DIR moves it.  Built from the home
    folder here instead, every test that imported app.py wrote a 'build'
    entry into the installed app's record (seen live 15 Dec 2026)."""
    from desktop.platform_utils import get_log_dir
    return Path(get_log_dir()) / _FILENAME


def record(event: str, ok: bool, detail: str | None = None,
           **fields: Any) -> bool:
    """Append one durable line.  Returns whether it was written.

    ``event``  what was decided or attempted, e.g. 'companion_window'.
    ``ok``     whether it worked.  A bool, not a message, so a reader can
               grep for failures without parsing prose.
    ``detail`` the reason -- an exception's text on failure, or what was
               chosen on success.  This is the part that was being lost.

    The return value exists so a caller CAN check, not so it must: every
    failure here is already logged, and no caller should branch on whether
    its own diagnostics landed.
    """
    entry = {'ts': time.time(),
             'when': time.strftime('%Y-%m-%d %H:%M:%S'),
             'event': str(event),
             'ok': bool(ok)}
    if detail:
        entry['detail'] = str(detail)[:2000]
    for k, v in fields.items():
        try:
            json.dumps(v)          # keep the line readable and valid
            entry[k] = v
        except (TypeError, ValueError):
            entry[k] = repr(v)[:200]

    try:
        path = record_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(entry) + '\n')
        _trim(path)
        return True
    except Exception as e:
        # Logged, never raised: a boot must not fail because its own
        # diagnostics could not be written.
        logger.debug('boot_record skipped (%s): %s', event, e)
        return False


def _trim(path: Path) -> None:
    """Keep the most recent MAX_LINES.  Best-effort, never fatal."""
    try:
        with open(path, encoding='utf-8') as fh:
            lines = fh.readlines()
        if len(lines) <= MAX_LINES:
            return
        tmp = path.with_suffix('.jsonl.tmp')
        with open(tmp, 'w', encoding='utf-8') as fh:
            fh.writelines(lines[-MAX_LINES:])
        os.replace(tmp, path)       # atomic; a reader never sees a half file
    except Exception as e:
        logger.debug('boot_record trim skipped: %s', e)


def read_recent(event: str | None = None, limit: int = 20) -> list:
    """The last `limit` records, newest first, optionally one event only.

    For a person or a later session asking "what happened at the last few
    boots" without grepping a 20 MB log that no longer holds it.
    """
    try:
        path = record_path()
        if not path.exists():
            return []
        out = []
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue        # a torn line must not hide the rest
                if event is None or entry.get('event') == event:
                    out.append(entry)
        return out[-limit:][::-1]
    except Exception as e:
        logger.debug('boot_record read skipped: %s', e)
        return []


#: The record event that names the build, once per boot.
BUILD_EVENT = 'build'

_UNKNOWN = 'unknown'


def _source_root() -> str:
    """Nunba's source tree: this file is desktop/boot_record.py."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def build_identity(install_dir: str | None = None,
                   repo_root: str | None = None) -> dict:
    """The commits this app was built from.  The one reader.

    Read order (the order /api/harthash has always used; it now calls this):
      1. BUILD_INFO.txt in ``install_dir`` -- scripts/build.py writes it
         beside the exe on every freeze (BUILD_SHA, HARTOS_SHA, BUILD_TIME,
         BUILD_PLATFORM).
      2. build_hashes.json there -- installs from before 2026-04-27.
      3. ``git rev-parse --short HEAD`` in the source tree and its sibling
         repos under ``repo_root``'s parent -- a source run has no
         BUILD_INFO.txt.

    ``install_dir`` defaults to the exe's folder when frozen, else the
    source tree.  Never raises; a value that cannot be read is 'unknown'.
    """
    if install_dir is None:
        install_dir = (os.path.dirname(os.path.abspath(sys.executable))
                       if getattr(sys, 'frozen', False) else _source_root())

    info_file = os.path.join(install_dir, 'BUILD_INFO.txt')
    if os.path.isfile(info_file):
        try:
            kv: dict = {}
            with open(info_file, encoding='utf-8') as fh:
                for ln in fh:
                    if '=' in ln:
                        k, v = ln.strip().split('=', 1)
                        kv[k.strip()] = v.strip()
            return {
                'nunba': kv.get('BUILD_SHA', _UNKNOWN),
                'hartos': kv.get('HARTOS_SHA', _UNKNOWN),
                'hevolveai': kv.get('HEVOLVEAI_SHA', _UNKNOWN),
                'hevolve_database': kv.get('HEVOLVE_DATABASE_SHA', _UNKNOWN),
                'build_time': kv.get('BUILD_TIME', _UNKNOWN),
                'build_platform': kv.get('BUILD_PLATFORM', sys.platform),
                'source': 'BUILD_INFO.txt',
            }
        except Exception as e:
            logger.warning('build identity: BUILD_INFO.txt parse failed: %s', e)

    legacy = os.path.join(install_dir, 'build_hashes.json')
    if os.path.isfile(legacy):
        try:
            with open(legacy, encoding='utf-8') as fh:
                data = json.load(fh)
            data.setdefault('source', 'build_hashes.json')
            return data
        except Exception as e:
            logger.debug('build identity: build_hashes.json unreadable: %s', e)

    root = repo_root or _source_root()
    repos = {
        'nunba': root,
        'hartos': os.path.join(root, '..', 'HARTOS'),
        'hevolve_database': os.path.join(root, '..', 'Hevolve_Database'),
        'hevolveai': os.path.join(root, '..', 'hevolveai'),
    }
    # One git spawn per repo; without the hide flags each one flashes a
    # console window on Windows.
    try:
        from desktop.platform_utils import get_subprocess_flags
        flags = get_subprocess_flags()
    except Exception:
        flags = {}
    hashes: dict = {}
    for name, path in repos.items():
        try:
            r = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'],
                               capture_output=True, text=True, cwd=path,
                               timeout=5, **flags)
            hashes[name] = r.stdout.strip() if r.returncode == 0 else _UNKNOWN
        except Exception:
            hashes[name] = _UNKNOWN
    hashes['build_time'] = 'dev-mode'
    hashes['source'] = 'live-git'
    return hashes


def record_build_identity(install_dir: str | None = None) -> dict:
    """Name the commits this boot runs: one '[BUILD]' log line and one
    'build' record.  Returns what was read, or {} if nothing could be.

    Called once per boot -- app.py right after its startup line, main.py
    when run on its own.  gui_app.log rotates within about a day, so the
    record is the copy that is still there when the question is asked.
    Never raises.
    """
    try:
        info = build_identity(install_dir)
        nunba = info.get('nunba') or _UNKNOWN
        hartos = info.get('hartos') or _UNKNOWN
        parts = [f'nunba={nunba}', f'hartos={hartos}']
        for extra in ('hevolveai', 'hevolve_database'):
            if info.get(extra) not in (None, '', _UNKNOWN):
                parts.append(f'{extra}={info[extra]}')
        built = info.get('build_time', _UNKNOWN)
        source = info.get('source', _UNKNOWN)
        parts += [f'built={built}', f'source={source}']
        line = ' '.join(parts)
        logger.info('[BUILD] %s', line)
        record(BUILD_EVENT, _UNKNOWN not in (nunba, hartos), detail=line,
               nunba=nunba, hartos=hartos, build_time=built, source=source)
        return info
    except Exception as e:
        logger.warning('[BUILD] build identity not recorded: %s', e)
        return {}
