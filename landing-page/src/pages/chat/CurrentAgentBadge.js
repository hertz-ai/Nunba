/**
 * The selected agent under the Nunba title, top left of the desktop page.
 *
 * Owner 2026-11-28, asked again 2026-12-01: "which agent is currently
 * selected along with persona with lesser agent detail on hover and on click
 * take to detailed agent page near "Nunba" at top left of desktop".
 *
 * The badge says the agent in front, with the persona its replies name
 * (utils/agentPersona: "<agent> · <persona>", nothing guessed).  Hovering
 * grows a small card (MUI Tooltip with Zoom: the inflating bubble) with what
 * the /prompts entry carries about it; it goes on hover-out.  A click opens
 * the agent's page (onOpen; Demopage routes it to /social/agent/<id>).
 */
import Tooltip from '@mui/material/Tooltip';
import Zoom from '@mui/material/Zoom';
import React from 'react';

import {withPersona} from '../../utils/agentPersona';

const known = (v) => v !== undefined && v !== null && String(v) !== '';

/**
 * The hover card's lines, [label, value], from the agent's /prompts entry
 * (hart_intelligence_entry get_prompts: prompt_id, flow_count, has_recipe,
 * is_public, source).  A fact the entry does not carry is left out.
 */
export function agentFacts(agent) {
  if (!agent) return [];
  const facts = [];
  if (known(agent.prompt_id)) facts.push(['Agent id', String(agent.prompt_id)]);
  if (known(agent.flow_count)) facts.push(['Flows', String(agent.flow_count)]);
  if (typeof agent.has_recipe === 'boolean') {
    facts.push(['Status', agent.has_recipe ? 'Ready' : 'Being created']);
  }
  if (typeof agent.is_public === 'boolean') {
    facts.push(['Visibility', agent.is_public ? 'Public' : 'Private']);
  }
  const where = agent.source || agent.type;
  if (where === 'local') facts.push(['Runs', 'On this device']);
  else if (where === 'cloud') facts.push(['Runs', 'In the cloud']);
  return facts;
}

export default function CurrentAgentBadge({agent, persona, onOpen}) {
  if (!agent || !known(agent.name)) return null;
  const facts = agentFacts(agent);
  const label = withPersona(agent.name, persona);
  const card = (
    <div style={{padding: 4, minWidth: 180}}>
      <div style={{fontWeight: 600, marginBottom: 6}}>{label}</div>
      {facts.map(([what, value]) => (
        <div key={what} style={{display: 'flex', justifyContent: 'space-between', gap: 12, fontSize: 12}}>
          <span style={{opacity: 0.7}}>{what}</span>
          <span>{value}</span>
        </div>
      ))}
      <div style={{marginTop: 6, fontSize: 11, opacity: 0.6}}>Click to open the agent&apos;s page</div>
    </div>
  );
  return (
    <Tooltip title={card} placement="right-start" arrow TransitionComponent={Zoom}>
      <button
        type="button"
        data-testid="current-agent-badge"
        onClick={() => onOpen && onOpen(agent)}
        aria-label={`${label}: open the agent's page`}
        className="btn-feedback text-left text-white text-sm truncate max-w-full"
        style={{background: 'none', border: 'none', padding: 0, cursor: 'pointer'}}
      >
        {label}
      </button>
    </Tooltip>
  );
}
