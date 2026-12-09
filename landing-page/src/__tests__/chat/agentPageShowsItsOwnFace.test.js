/* eslint-disable */
/**
 * #38 (seen live 7 Dec on #35): the agent's page (Social/Agents/AgentProfilePage) showed the robot
 * icon and "No description available for this agent." for an agent made on this device, and in a
 * narrow window (<= 768 px) the menu had no badge for the agent in front.
 *
 * A /prompts row gives the face as teacher_image_url / image_url (All Agents and the chat list
 * read those) and a local agent's text as `prompt` (HARTOS get_prompts puts the record's goal
 * there).  The page read only avatar_url, which no /prompts row gives, and no `prompt`.
 *
 * Red by reading on unchanged code: agentFace does not exist (the cut below fails), the hero drew
 * agent.avatar_url, and AgentSidebar's narrow menu rendered no CurrentAgentBadge.
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import {render, screen, fireEvent} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';

const PAGE = fs.readFileSync(
  path.join(__dirname, '..', '..', 'components', 'Social', 'Agents', 'AgentProfilePage.jsx'),
  'utf8').replace(/\r\n/g, '\n');

// The page is too large to render here, so its derived values are cut out and run as written.
function derived(agent) {
  const a = PAGE.indexOf('  const agentDescription =');
  const m = PAGE.indexOf('  const agentFace =', a);
  if (a < 0 || m < 0) throw new Error('AgentProfilePage: agentDescription / agentFace not found');
  const body = PAGE.slice(a, PAGE.indexOf(';', m) + 1);
  // eslint-disable-next-line no-new-func
  return new Function('agent', `${body}\nreturn {agentDescription, agentFace};`)(agent);
}

// A row as /prompts gives a face agent made here (Documents/Nunba/data/prompts/368.json + the
// portrait HARTOS lists for its teacher_avatar_id).
const LOCAL = {
  name: 'Rumi', prompt_id: 368, prompt: 'To be a cute, friendly Tamil-speaking companion',
  image_url: '/uploads/avatars/7ec8837e8c38_Rumi.jpg',
  teacher_image_url: '/uploads/avatars/7ec8837e8c38_Rumi.jpg',
};

describe("the agent's page shows its own face and words (#38)", () => {
  test('an agent made on this device: its portrait and its goal', () => {
    expect(derived(LOCAL)).toEqual({
      agentFace: '/uploads/avatars/7ec8837e8c38_Rumi.jpg',
      agentDescription: 'To be a cute, friendly Tamil-speaking companion',
    });
  });

  test('a row with only a picture of its own, or only avatar_url, still shows it', () => {
    expect(derived({name: 'A', image_url: '/a.jpg'}).agentFace).toBe('/a.jpg');
    expect(derived({name: 'B', avatar_url: '/b.jpg'}).agentFace).toBe('/b.jpg');
  });

  // Review rv_page_NO F2: /prompts carries a local agent's face as `avatar` (Agents.js card chain).
  test('a local agent whose only face field is avatar shows that face, not the robot icon', () => {
    expect(derived({name: 'D', avatar: '/uploads/avatars/d.png'}).agentFace).toBe('/uploads/avatars/d.png');
  });

  test("the portrait /prompts lists comes before the row's own picture", () => {
    expect(derived({teacher_image_url: '/face.jpg', image_url: '/poster.jpg'}).agentFace)
      .toBe('/face.jpg');
  });

  test('a description the agent has still comes first; nothing at all leaves the robot icon', () => {
    expect(derived({video_text: 'Own words', prompt: 'goal'}).agentDescription).toBe('Own words');
    expect(derived({name: 'C'})).toEqual({agentFace: '', agentDescription: ''});
  });

  test('the hero draws that face', () => {
    expect(PAGE).toMatch(/\{agentFace \? \(\s*<img\s+src=\{agentFace\}/);
    expect(PAGE).not.toMatch(/src=\{agent\.avatar_url\}/);
  });
});

jest.mock('../../assets/images/AgentPoster.png', () => 'agent-poster.png', {virtual: true});
jest.mock('../../pages/OtpAuthModal', () => ({__esModule: true, default: () => null}));
jest.mock('../../components/HART/HARTSpeechPlayer', () => ({__esModule: true, default: () => null}));
jest.mock('lucide-react', () => ({
  ChevronRight: () => null, Menu: () => null, Star: () => null, Plus: () => null, X: () => null,
}));

describe('the narrow menu names the agent in front (#38)', () => {
  // eslint-disable-next-line global-require
  const AgentSidebar = require('../../pages/chat/AgentSidebar').default;
  const props = {
    screenWidth: 700, showContent: false, onMouseEnterSidebar: () => {},
    onMouseLeaveSidebar: () => {}, isOpen: true, setIsOpen: () => {}, isAuthenticated: true,
    isGuestMode: false, decryptedEmail: '', decryptedUserId: 'uid-1', token: 't',
    isTextMode: false, setIsTextMode: () => {}, isModalOpen: false, setIsModalOpen: () => {},
    sessionExpiredMessage: '', isLocalRoute: false, items: [], handleCreateAgentClick: () => {},
    handleButtonClick: () => {}, handleImgError: () => {}, setShowAgentsOverlay: () => {},
    LogOutUser: () => {}, toggleDropdown: () => {},
  };

  test('the open menu shows the badge under the title; a click opens the agent page', () => {
    const onOpenAgent = jest.fn();
    render(
      <MemoryRouter>
        <AgentSidebar {...props} currentAgent={LOCAL} onOpenAgent={onOpenAgent} />
      </MemoryRouter>);
    const badge = screen.getByTestId('current-agent-badge');
    expect(badge.textContent).toBe('Rumi');
    fireEvent.click(badge);
    expect(onOpenAgent).toHaveBeenCalledWith(LOCAL);
  });

  test('with no agent in front the menu has no badge', () => {
    render(<MemoryRouter><AgentSidebar {...props} /></MemoryRouter>);
    expect(screen.queryByTestId('current-agent-badge')).toBeNull();
  });
});
