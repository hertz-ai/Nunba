/* eslint-disable */
/**
 * #221, owner 12-08 ~22:42 on build #37: on the All Agents page an agent's card plays its idle video
 * when it has one.  The card drew only the agent's picture, though the listing row carries the
 * agent's idle clip in its fillers (HARTOS with_idle_face), the same clip its chat panel plays.
 *
 * The clip plays over the picture, silent and looping: the picture shows until the clip's first
 * frame, and stays if the clip cannot play.  The link is the page's one pick (utils/idleFace
 * idleLinkOf).  The real Agents overlay is drawn, as allAgentsShowEachAgentsOwnFace does.
 */
import React from 'react';
import {act, fireEvent, render, screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';

jest.mock('../../../assets/images/AgentPoster.png', () => 'agent-poster.png', {virtual: true});
jest.mock('../../../components/footer', () => ({__esModule: true, default: () => null}));
jest.mock('../../../components/navbar', () => ({__esModule: true, default: () => null}));
jest.mock('lucide-react', () => {
  const React = require('react');
  return new Proxy({}, {
    get: (_t, name) => (name === '__esModule' ? true : (props) => React.createElement('svg', props)),
  });
});
jest.mock('react-toastify', () => ({
  __esModule: true,
  ToastContainer: () => null,
  toast: {error: jest.fn(), success: jest.fn()},
}));
jest.mock('../../../services/socialApi', () => ({__esModule: true, chatApi: {getPrompts: jest.fn()}}));
jest.mock('../../../hooks/useAuthSession', () => ({
  __esModule: true,
  default: () => ({identity: {user_id: '10202'}}),
}));

import Agents from '../../../components/Agent/Agents';

const PICTURE = '/uploads/avatars/face_test_cut.png';
const IDLE = '/avatar/idle/1796757290938.mp4';
const WITH_CLIP = {prompt_id: 1796757290938, name: 'Face Test Cut', image_url: PICTURE,
  fillers: [{type: 'idle', page_link: IDLE, source: 'local_face'}]};
const NO_CLIP = {prompt_id: 1796757290939, name: 'Face Test Kept', image_url: '/uploads/avatars/kept.png',
  fillers: []};

function drawn(rows) {
  return render(
    <MemoryRouter>
      <Agents isOverlay predefinedAgents={rows} onAgentSelect={() => {}} onClose={() => {}} />
    </MemoryRouter>,
  );
}

const cardOf = (name) => screen.getByAltText(name).closest('.agent-card__media');

test("an agent with an idle clip: its card plays the clip over its picture, silent, looping, while hovered", () => {
  drawn([WITH_CLIP, NO_CLIP]);
  const media = cardOf('Face Test Cut');
  fireEvent.mouseEnter(media.closest('.agent-card'));
  const video = media.querySelector('video');
  expect(video).not.toBeNull();
  expect(video.getAttribute('src')).toBe(IDLE);
  expect(video.hasAttribute('autoplay')).toBe(true);
  expect(video.hasAttribute('loop')).toBe(true);
  expect(video.muted).toBe(true);
  // The picture stays under it: shown until the clip's first frame, and if the clip cannot play.
  expect(screen.getByAltText('Face Test Cut').getAttribute('src')).toBe(PICTURE);
});

test('an agent with no idle clip keeps its picture only', () => {
  drawn([WITH_CLIP, NO_CLIP]);
  expect(cardOf('Face Test Kept').querySelector('video')).toBeNull();
});

test('fillers in another shape (not a list) draw the picture, never break the list', () => {
  drawn([{...NO_CLIP, fillers: {idle: IDLE}}]);
  expect(cardOf('Face Test Kept').querySelector('video')).toBeNull();
});

// #297, owner 14 Dec on build #51: "after adding idle video the agents page is slow".  Every card
// with a clip played it at once (63 of 96 agents had one).  A clip loads only while its card is
// hovered or focused.
test('no card plays its clip until it is hovered or focused, and it stops when left', () => {
  const many = Array.from({length: 12}, (_, i) => ({...WITH_CLIP, prompt_id: 2000 + i, name: `Face ${i}`}));
  const {container} = drawn(many);
  expect(container.querySelectorAll('video').length).toBe(0);
  const card = cardOf('Face 3').closest('.agent-card');
  fireEvent.mouseEnter(card);
  expect(container.querySelectorAll('video').length).toBe(1);
  expect(cardOf('Face 3').querySelector('video')).not.toBeNull();
  fireEvent.mouseLeave(card);
  expect(container.querySelectorAll('video').length).toBe(0);
  fireEvent.focus(card);
  expect(cardOf('Face 3').querySelector('video')).not.toBeNull();
  fireEvent.blur(card);
  expect(container.querySelectorAll('video').length).toBe(0);
});

test("mouse and focus share the card: leaving a focused card, or tabbing to its Talk button, keeps the one clip playing (rv_ac41 F2)", () => {
  const {container} = drawn([WITH_CLIP, NO_CLIP]);
  const card = cardOf('Face Test Cut').closest('.agent-card');
  const talk = card.querySelector('button');
  expect(talk).not.toBeNull();
  act(() => card.focus());                    // real focus: document.activeElement is the card
  fireEvent.mouseEnter(card);
  const clip = card.querySelector('video');
  expect(clip).not.toBeNull();
  fireEvent.mouseLeave(card);                 // the mouse goes, focus stays on the card
  expect(card.querySelector('video')).toBe(clip);
  // A Tab to the Talk button, as a browser delivers it: the card's focusout (relatedTarget =
  // the button) is handled and rendered before the button's focusin bubbles to the card.
  fireEvent.blur(card, {relatedTarget: talk});
  expect(card.querySelector('video')).toBe(clip);
  fireEvent.focus(talk);
  expect(card.querySelector('video')).toBe(clip);   // the same element: never unmounted, never restarted
  act(() => card.blur());                     // focus leaves the card with no mouse over it
  expect(container.querySelectorAll('video').length).toBe(0);
});
