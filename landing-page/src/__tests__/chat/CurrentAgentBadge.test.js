/* eslint-disable */
/**
 * The selected agent under the Nunba title (owner 2026-11-28; asked again
 * 2026-12-01: "which agent is currently selected along with persona with
 * lesser agent detail on hover and on click take to detailed agent page
 * near "Nunba" at top left of desktop").
 *
 * The badge names the agent in front; its hover card (an inflating bubble
 * that goes on hover-out) gives the agent's id, flows and creation status
 * from the /prompts entry; a click opens the agent's page.
 */
import React from 'react';
import {render, screen, fireEvent} from '@testing-library/react';

import CurrentAgentBadge, {agentFacts} from '../../pages/chat/CurrentAgentBadge';

const EINSTEIN = {name: 'Einstein', prompt_id: 1796072370280, flow_count: 1,
                  has_recipe: false, is_public: false, source: 'local'};

describe('what the hover card says', () => {
  test('id, flows, creation status, visibility and where it runs, from the /prompts entry', () => {
    expect(agentFacts(EINSTEIN)).toEqual([
      ['Agent id', '1796072370280'],
      ['Flows', '1'],
      ['Status', 'Being created'],
      ['Visibility', 'Private'],
      ['Runs', 'On this device'],
    ]);
    expect(agentFacts({...EINSTEIN, has_recipe: true, is_public: true, source: 'cloud'}))
      .toEqual(expect.arrayContaining([['Status', 'Ready'], ['Visibility', 'Public'], ['Runs', 'In the cloud']]));
  });

  test('a fact the entry does not carry is left out, never guessed', () => {
    expect(agentFacts({name: 'Hevolve'})).toEqual([]);
    expect(agentFacts(null)).toEqual([]);
  });
});

describe('the badge', () => {
  test('names the agent in front and opens its page on click', () => {
    const onOpen = jest.fn();
    render(<CurrentAgentBadge agent={EINSTEIN} onOpen={onOpen} />);
    const badge = screen.getByTestId('current-agent-badge');
    expect(badge.textContent).toContain('Einstein');
    fireEvent.click(badge);
    expect(onOpen).toHaveBeenCalledWith(EINSTEIN);
  });

  test('hovering it shows the card with the agent\'s facts', async () => {
    render(<CurrentAgentBadge agent={EINSTEIN} onOpen={jest.fn()} />);
    fireEvent.mouseOver(screen.getByTestId('current-agent-badge'));
    expect(await screen.findByText('Being created')).toBeInTheDocument();
    expect(screen.getByText('1796072370280')).toBeInTheDocument();
  });

  test('no agent in front: no badge', () => {
    const {container} = render(<CurrentAgentBadge agent={null} onOpen={jest.fn()} />);
    expect(container.textContent).toBe('');
  });
});
