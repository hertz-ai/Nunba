/**
 * How the agent audit page (Social/Agents/AgentAuditPage TrailView) words one
 * line of the HARTOS audit trail (security/audit_trail.py).  Pure functions,
 * so the wording is tested without the page.
 */

// How each kind of line is named on the page (wording only).  WHICH kinds
// the page offers comes from HARTOS with the lines (meta.kinds, from
// security.audit_trail.VIEW_KINDS), so this file keeps no copy of that list.
// security_event is an entry of HARTOS's security event log
// (ImmutableAuditLog), shown in the same trail.  Raw video is not a kind:
// camera input reaches the trail as video_caption.
export const TRAIL_KIND_LABELS = {
  message: 'Messages',
  transcript: 'Transcripts',
  audio: 'Audio',
  file: 'Files',
  image_caption: 'Image captions',
  screen_caption: 'Screen captions',
  video_caption: 'Video captions',
  llm_call: 'Model calls',
  speech_out: 'Spoken replies',
  video_out: 'Video replies',
  action: 'Actions',
  security_event: 'Security events',
};

// The filter chips: 'All', then each kind the server says the page can
// filter by, named from TRAIL_KIND_LABELS, or by the kind itself when this
// page has no name for it yet.
export function trailKindFilters(kinds) {
  const offered = Array.isArray(kinds)
    ? kinds.filter((k) => typeof k === 'string' && k)
    : [];
  return [['', 'All'], ...offered.map((k) => [k, TRAIL_KIND_LABELS[k] || k])];
}

// Who acted, then the agent's role and the person's role as separate labels:
// a person's role is never an agent's, nor the reverse (owner, 2026-11-07).
export function trailWho(row) {
  const parts = [row.actor || row.dir];
  if (row.agent_role) parts.push(`agent role: ${row.agent_role}`);
  const pr = row.person_role;
  if (pr) {
    const bits = [pr.kind, pr.admin ? 'admin' : null, pr.tier ? `tier ${pr.tier}` : null]
      .filter(Boolean);
    if (bits.length) parts.push(`person: ${bits.join(', ')}`);
  }
  return parts.filter(Boolean).join(' · ');
}

// The line's words, or what it points at, and whether text was cut or held.
export function trailBody(row) {
  if (row.text) {
    // HARTOS counts characters as code points; a JS string's length counts
    // UTF-16 units, so an emoji would count twice and hide the cut.
    const kept = [...row.text].length;
    return row.text_len > kept
      ? `${row.text}\n… first ${kept} of ${row.text_len} characters kept; the checksum covers all of them`
      : row.text;
  }
  const ex = row.extra || {};
  const name = ex.name || (ex.names && Object.values(ex.names)[0]) || row.ref || '';
  const bits = [ex.event, name, row.model, ex.step, ex.state].filter(Boolean);
  if (row.text_len) bits.push(`text withheld (${row.text_len} characters; checksum kept)`);
  return bits.join(' · ') || row.kind;
}

// What the whole-node check says, as the page's chip: label, colour and a
// title naming every part checked.  HARTOS checks the trail's day files AND
// walks the security event log newest first (event_log: ok, reason,
// checked, total, newest_checked_id, oldest_checked_id, broken_ranges).  Red
// "broken" means something failed its hash: a day file, or event-log
// entries, even when a read failed after them.  Orange "event log not
// checked" means none of the event log was read (HARTOS could not, or an
// older HARTOS does not check it), which is not tampering; orange "partly
// checked (N ...)" means only N entries were read, because the walk stopped
// before the oldest or a read failed partway.  "intact" only when both
// stores were read whole and valid.  HARTOS also says when it could not read
// its list of closed days (manifest_unreadable: the error's type name): a
// deleted day file would then not show as missing, so the trail is never
// called intact and the title says why.
// `check` is {state: 'checking'|'failed'|'done', ...answer}.
export function trailCheckChip(check) {
  if (check.state === 'checking') {
    return {label: 'Checking the whole trail…', color: 'rgba(255,255,255,0.4)', title: ''};
  }
  if (check.state === 'failed') {
    return {label: 'Trail not checked', color: '#FF9800', title: check.why};
  }
  const segments = check.segments || [];
  const missing = check.missing || [];
  const ev = check.event_log;
  const read = ev && ev.checked > 0;
  // Nothing of the event log was read: no event_log at all (an older
  // HARTOS), ok null, or HARTOS 3f65a9d8e's ok false with no total.
  const evUnread = !ev || (!read && (ev.ok == null || (ev.ok === false && ev.total == null)));
  const trailParts = [
    ...missing.map((m) => `day file missing: ${m}`),
    ...segments.filter((s) => !s.ok).map((s) => `${s.segment}: ${s.reason}`),
  ];
  // HARTOS's reason names the first broken ranges ("Chain broken at entries
  // 1-2, 6-7 and 15+ more ranges, ..."); every other range it returned is
  // listed after it, so none is dropped and none repeated.  Should that
  // wording change, nothing matches and every range is listed.
  const ranges = (ev && ev.broken_ranges) || [];
  const rangeText = (r) => (r.from_id === r.to_id ? `${r.from_id}` : `${r.from_id}-${r.to_id}`);
  const named = new Set(((ev && ev.reason || '').match(
    /broken at entr(?:y|ies) (.+?)(?: and \d+\+? more ranges|, between ids |: )/) || ['', ''])[1]
    .split(', '));
  const unnamed = ranges.filter((r) => !named.has(rangeText(r)));
  const unlisted = check.manifest_unreadable;
  const title = [
    trailParts.length
      ? `Trail: ${trailParts.join('; ')}`
      : `Trail: ${segments.length} day file(s) checked, every agent's lines${unlisted ? '' : ', intact'}`,
    unlisted
      ? `The list of closed days could not be read (${unlisted}), so a deleted day would not show`
      : '',
    ev ? `Security event log: ${ev.reason}` : 'Security event log: not checked by this node',
    ev && ev.newest_checked_id != null
      ? `Entries ${ev.oldest_checked_id} to ${ev.newest_checked_id} checked, newest first`
      : '',
    unnamed.length
      ? `${unnamed.length < ranges.length ? 'Also broken' : 'Broken entries'}: `
        + unnamed.map((r) => (r.from_id === r.to_id ? `${r.from_id}`
          : `${r.from_id} to ${r.to_id} (${r.count})`)).join(', ')
        + (ev.ranges_capped ? ', and more ranges HARTOS did not list' : '')
      : '',
  ].filter(Boolean).map((s) => (/[.!?…]$/.test(s) ? s : `${s}.`)).join(' ');
  if (trailParts.length || (ev && ev.ok === false && !evUnread)) {
    return {label: 'Whole trail on this node: broken', color: '#F44336', title};
  }
  if (evUnread) {
    return {label: 'Whole trail on this node: event log not checked', color: '#FF9800', title};
  }
  if (!check.ok || (ev && ev.checked !== ev.total)) {
    const n = (v) => Number(v).toLocaleString('en-US');
    const count = !read ? ''
      : ev.total != null ? ` (${n(ev.checked)} of ${n(ev.total)} event-log entries)`
        : ` (${n(ev.checked)} event-log entries)`;
    return {label: `Whole trail on this node: partly checked${count}`, color: '#FF9800',
      title};
  }
  return {label: 'Whole trail on this node: intact', color: '#4CAF50', title};
}

// Why the trail could not be read, so a refusal never looks like "nothing
// recorded".  The calls pass keepStatus, so the rejection carries the status.
export function trailError(err) {
  if (err?.status === 403) return "Only this agent's owner or an admin can read its trail.";
  if (err?.status === 404) return 'This node does not serve the audit trail yet.';
  const why = err?.error || err?.data?.error || err?.message;
  return `The trail could not be read${why ? `: ${why}` : ''}.`;
}
