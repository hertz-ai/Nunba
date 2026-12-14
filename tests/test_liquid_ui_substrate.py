"""Drift-guard for the Liquid UI substrate contract.

Every `agent_ui_update(...)` emit type in HARTOS/Nunba product code must be:
  1. allowlisted in HARTOS `liquid_ui_service.COMPONENT_TYPES`, AND
  2. rendered in Nunba `landing-page/src/components/AgentOverlay/AgentOverlay.jsx`
     `OverlayContent` switch, or ignored on purpose by that file's
     `handleEvent` (`if (type === 'a' || type === 'b') return;`): such a type
     has its own UI elsewhere, or none, and must never be drawn as raw JSON.

Wires the `scripts/probe_liquid_ui_audit.py` walker into pytest so
regression-by-typo or regression-by-missing-renderer is caught at PR.
The walker skips tests/ folders, where tests push made-up types on purpose
to check that HARTOS refuses them.

Captured 2026-05-14 after the audit found 4 substrate bugs that
shipped silently (qr_pair / oauth_link / toast / meet_copliot).

The trees were C:/Users/sathi paths until 2026-12-07.  Anywhere else the
walker saw no tree: the first two checks passed on empty sets and the third
failed (CI run 47710153497).  HARTOS is now found by tests/hartos_root.py,
Nunba by this file's folder.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

from tests.hartos_root import hartos_root, searched

# Allow importing the audit script as a module.
_REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO / 'scripts'))

import probe_liquid_ui_audit as audit  # noqa: E402


def _gather():
    root = hartos_root()
    if root is None:
        pytest.skip(f'HARTOS tree not found (looked at {searched()})')
    hart = pathlib.Path(root)
    nunba = _REPO
    sites = audit.scan_emit_sites(hart) + audit.scan_emit_sites(nunba)
    emitted = {ty for _, ty in sites}
    allowlist = audit.parse_component_types(
        hart / 'integrations' / 'agent_engine' / 'liquid_ui_service.py')
    overlay = (nunba / 'landing-page' / 'src' / 'components'
               / 'AgentOverlay' / 'AgentOverlay.jsx')
    switch = audit.parse_switch_cases(overlay)
    dropped = audit.parse_dropped_types(overlay)
    return sites, emitted, allowlist, switch, dropped


def test_every_emit_type_is_allowlisted():
    _, emitted, allowlist, _, _ = _gather()
    not_allowed = emitted - allowlist
    assert not not_allowed, (
        "Liquid UI emits would be rejected by HARTOS allowlist: "
        f"{sorted(not_allowed)}.  Add them to COMPONENT_TYPES in "
        "HARTOS/integrations/agent_engine/liquid_ui_service.py."
    )


def test_every_emit_type_has_web_renderer():
    _, emitted, _, switch, dropped = _gather()
    no_renderer = emitted - switch - dropped
    assert not no_renderer, (
        "Liquid UI emits have no web renderer (will show JSON blob): "
        f"{sorted(no_renderer)}.  Add a case to OverlayContent in "
        "Nunba/landing-page/src/components/AgentOverlay/AgentOverlay.jsx, "
        "or, for a type the page shows elsewhere or not at all, add it to "
        "handleEvent's drop line there: if (type === 'a' || ...) return;"
    )


def test_audit_script_executes_cleanly():
    """The probe script itself must not crash on the current tree."""
    sites, _, allowlist, switch, dropped = _gather()
    assert len(sites) > 0, "Audit found 0 emit sites — walker is broken"
    assert len(allowlist) >= 20, (
        f"Allowlist parsed only {len(allowlist)} types — "
        "COMPONENT_TYPES parser may be broken")
    assert len(switch) >= 15, (
        f"Switch parsed only {len(switch)} cases — "
        "OverlayContent parser may be broken")
    assert dropped, (
        "handleEvent's drop line parsed no types (agent_message is one) — "
        "parse_dropped_types may be broken")


_OVERLAY = """
function OverlayContent({ data }) {
  const type = data.type;
  if (type === 'before_handle_event') return;
  switch (type) {
    case 'notification': return null;
    default: return null;
  }
}

export default function AgentOverlay({ navigate }) {
  const handleEvent = useCallback((payload, opts) => {
    const type = payload.type || 'notification';
    if (type === 'agent_contact_request' || type === 'agent_message') return;
    if (type === 'app_installed'
        || type === "home_compose") { return; }
    if (type === 'navigate' && navigate && payload.target) {
      navigate(payload.target);
      return;
    }
    setOverlays((prev) => {
      if (type === 'qr_pair') {
        const i = prev.length;
        if (i >= 0) return prev;
      }
      return prev;
    });
  }, [navigate]);
  const putOff = useCallback((type) => {
    if (type === 'after_handle_event') return;
  }, []);
}
"""


def test_the_drop_parser_reads_handle_events_type_only_returns(tmp_path):
    """A drop is an `if` in handleEvent whose condition is only type
    comparisons and whose body only returns, on one line or wrapped.  The
    navigate line is not one: without a navigate prop it falls through to a
    card.  The same statement in another function is not handleEvent's."""
    overlay = tmp_path / 'AgentOverlay.jsx'
    overlay.write_text(_OVERLAY, encoding='utf-8')

    assert audit.parse_dropped_types(overlay) == {
        'agent_contact_request', 'agent_message', 'app_installed', 'home_compose'}

    overlay.write_text(_OVERLAY.replace('const handleEvent', 'const onEvent'),
                       encoding='utf-8')
    assert audit.parse_dropped_types(overlay) == set()
    assert audit.parse_dropped_types(tmp_path / 'missing.jsx') == set()
