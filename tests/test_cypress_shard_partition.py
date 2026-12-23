"""quality.yml's Cypress shards: every spec runs exactly once, and the
games sweep runs in a shard of its own.

Why: games-to-completion.cy.js plays 25 games against per-game time budgets
(Checkers 600 s) and passes whether a game finishes or not.  On #99's CI
(run 46872596830) Checkers used its whole budget, the spec took 22 min
instead of 11, and round-robin had put it in shard 4 with 23 other specs, so
the 45 min job limit cancelled shard 4 during its last spec.  The fix gives
that spec its own matrix entry and time limit; this test runs the workflow's
own "Compute spec shard" script against the real spec folder for every
matrix entry and checks the partition.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip('yaml')

PROJECT_ROOT = Path(__file__).resolve().parents[1]
QUALITY = PROJECT_ROOT / '.github' / 'workflows' / 'quality.yml'
LANDING = PROJECT_ROOT / 'landing-page'
GAMES_SPEC = 'games-to-completion.cy.js'
pytestmark = pytest.mark.timeout(60)


def _job():
    data = yaml.safe_load(QUALITY.read_text(encoding='utf-8'))
    return data['jobs']['cypress-e2e']


def _shard_script() -> str:
    step = next(s for s in _job()['steps'] if s.get('id') == 'shard')
    lines = step['run'].splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith('python3 - <<'))
    end = max(i for i, ln in enumerate(lines) if ln.strip() == 'PY')
    return '\n'.join(lines[start + 1:end])


def _all_specs() -> set[str]:
    return {
        p.relative_to(LANDING).as_posix()
        for ext in ('js', 'jsx', 'ts', 'tsx')
        for p in LANDING.glob(f'cypress/e2e/**/*.cy.{ext}')
    }


def _run_shard(shard, tmp_path: Path) -> list[str]:
    script = _shard_script().replace('${{ matrix.shard }}', str(shard))
    out = tmp_path / f'out_{shard}.txt'
    out.write_text('', encoding='utf-8')
    proc = subprocess.run(
        [sys.executable, '-c', script], cwd=str(LANDING),
        env={**os.environ, 'GITHUB_OUTPUT': str(out)},
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, f'shard {shard} script failed: {proc.stdout}{proc.stderr}'
    m = re.search(r'^spec_pattern=(.*)$', out.read_text(encoding='utf-8'), re.M)
    assert m, f'shard {shard} wrote no spec_pattern'
    return [s.replace('\\', '/') for s in m.group(1).split(',') if s]


def test_matrix_has_a_games_entry():
    assert 'games' in _job()['strategy']['matrix']['shard']


def test_every_spec_runs_exactly_once_and_games_runs_alone(tmp_path):
    specs = _all_specs()
    assert any(s.endswith('/' + GAMES_SPEC) for s in specs), 'games spec missing'
    seen = []
    for shard in _job()['strategy']['matrix']['shard']:
        mine = _run_shard(shard, tmp_path)
        assert mine, f'shard {shard} got no specs'
        has_games = any(s.endswith('/' + GAMES_SPEC) for s in mine)
        if shard == 'games':
            assert len(mine) == 1 and has_games, f'games shard got {mine}'
        else:
            assert not has_games, f'shard {shard} still runs {GAMES_SPEC}'
        seen.extend(mine)
    dupes = sorted({s for s in seen if seen.count(s) > 1})
    assert not dupes, f'specs run in more than one shard: {dupes}'
    assert set(seen) == specs, f'specs never run: {sorted(specs - set(seen))}'


def test_games_shard_gets_a_longer_limit_than_the_other_shards():
    raw = str(_job()['timeout-minutes'])
    m = re.fullmatch(
        r"\$\{\{\s*matrix\.shard\s*==\s*'games'\s*&&\s*(\d+)\s*\|\|\s*(\d+)\s*\}\}", raw.strip())
    assert m, f'timeout-minutes is not a per-shard expression: {raw!r}'
    games_limit, other_limit = int(m.group(1)), int(m.group(2))
    assert other_limit == 45
    assert games_limit > other_limit
