"""GET /agents/sync lists each agent once, and not again as the copy pulled under its central id (#346).

Owner 2026-12-06 ~21:00 IST: "agent id that is minted in central is a primary key but the one in
local is some numbers so hopefully while we sync to cloud the duplication logic is handled in
canonical places".

* Central numbers a desktop-made agent with its own row: the speech agent is 95568353503 here and
  355 on central.  This desktop also holds the copy of it pulled under 355 (prompts/355.json).
* The signed-in page merges this listing into its agent list by prompt_id (Demopage.js
  mergeSyncedAgents, on every load).  So the copy came back as a second card after /prompts had
  left it out (review afafd08b of #346).
* The listing now passes through HARTOS's sync_engine.one_card_per_agent.  That is the one rule
  every big-id reader's list follows: a record whose id sync recorded as a listed agent's central
  copy is left out.  The record is push_recipe's own cache entry
  (core.recipe_sync.recorded_central_ids).  Nothing is matched by name.
"""
import json
import os
import sys

import pytest
from flask import Flask

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import routes.chatbot_routes as cr  # noqa: E402

pytestmark = pytest.mark.timeout(30)

_ME = '7'
_ORIGINAL = {'prompt_id': 95568353503, 'user_id': 7, 'creator_user_id': 7, 'name': 'Speech Buddy'}
_COPY = {'prompt_id': 355, 'user_id': 7, 'creator_user_id': 7, 'name': 'Speech Buddy'}


def _listed(tmp_path, monkeypatch, push_cache):
    """The ids /agents/sync lists for the caller: the original and its pulled copy on disk, the
    push cache (~/.hevolve/recipe_sync_state.json) holding ``push_cache``, in tmp_path."""
    from core import recipe_sync
    prompts = tmp_path / 'prompts'
    prompts.mkdir()
    for record in (_ORIGINAL, _COPY):
        (prompts / f"{record['prompt_id']}.json").write_text(json.dumps(record), encoding='utf-8')
    cache = tmp_path / 'recipe_sync_state.json'
    cache.write_text(json.dumps(push_cache), encoding='utf-8')
    monkeypatch.setattr(recipe_sync, '_PUSH_CACHE_FILE', str(cache))
    monkeypatch.setattr(cr, '_get_prompts_dir', lambda: str(prompts))
    monkeypatch.setattr(cr, '_get_user_id_from_auth', lambda: _ME)
    app = Flask(__name__)
    app.add_url_rule('/agents/sync', 'agents_sync_get', cr.agents_sync_get, methods=['GET'])
    resp = app.test_client().get('/agents/sync')
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return sorted(str(a['prompt_id']) for a in resp.get_json()['agents'])


def test_the_copy_pulled_under_the_central_id_is_not_a_second_agent(tmp_path, monkeypatch):
    got = _listed(tmp_path, monkeypatch, {
        '95568353503': {'checksum': 'x', 'settled': True, 'central_id': '355'}})
    assert got == ['95568353503']


def test_with_no_copy_recorded_both_stay_listed(tmp_path, monkeypatch):
    """Until a push records the central id, nothing is hidden on a guess."""
    got = _listed(tmp_path, monkeypatch, {'95568353503': {'checksum': 'x', 'settled': True}})
    assert got == ['355', '95568353503']
