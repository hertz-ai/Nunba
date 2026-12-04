"""A central agent in the desktop's agent list is labelled central.

Owner 12-02: "central agents are not shown in nunba desktop"; "always local +
central if internet available and only local agents if without internet".
HARTOS's get_prompts merges the node's agents with central's and marks each
row's ``source`` ('local' or 'cloud').  get_prompts_route stamped every HARTOS
row ORIGIN_LOCAL, so a central agent wore the local badge (landing-page
Agents.js OriginBadge) and could not be told apart.  Measured live 2026-12-03
on build #20 for the owner's account: 83 rows, 4 with source 'cloud', all 4
stamped origin 'local'.

The row's ``type`` is left as it was: the chat turn and local_count/
cloud_count read it (test_prompts_origin_stamp: origin is never an alias of
type).
"""
import importlib

import pytest
from flask import Flask


@pytest.fixture(scope='module')
def routes_mod():
    return importlib.import_module('routes.chatbot_routes')


def _listed(routes_mod, monkeypatch, rows, online=True):
    monkeypatch.setattr(routes_mod, 'HEVOLVE_PROMPTS_AVAILABLE', True)
    monkeypatch.setattr(routes_mod, 'get_prompts',
                        lambda user_id: {'prompts': [dict(r) for r in rows]}, raising=False)
    monkeypatch.setattr(routes_mod, 'check_internet_connection', lambda: online)
    app = Flask('central_agent_badge')
    with app.test_request_context('/prompts?user_id=u1'):
        listed = routes_mod.get_prompts_route().get_json()['prompts']
    return {str(p['prompt_id']): p for p in listed if 'prompt_id' in p}


def test_a_central_row_is_labelled_hive_and_a_node_row_local(routes_mod, monkeypatch):
    rows = _listed(routes_mod, monkeypatch, [
        {'prompt_id': 368, 'name': 'Rumi', 'source': 'local'},
        {'prompt_id': 83, 'name': 'Assistant', 'source': 'cloud', 'type': 'local'},
    ])
    assert rows['368']['origin'] == routes_mod.ORIGIN_LOCAL
    assert rows['83']['origin'] == routes_mod.ORIGIN_HIVE
    assert rows['83']['type'] == 'local'  # untouched: the chat turn reads it


def test_a_row_with_no_source_stays_local(routes_mod, monkeypatch):
    """An older HARTOS that does not mark source made only the node's own rows."""
    rows = _listed(routes_mod, monkeypatch, [{'prompt_id': 13, 'name': 'Agent 13'}])
    assert rows['13']['origin'] == routes_mod.ORIGIN_LOCAL
