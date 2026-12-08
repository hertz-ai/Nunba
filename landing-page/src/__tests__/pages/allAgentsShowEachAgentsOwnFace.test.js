/* eslint-disable */
/**
 * The All Agents list shows each agent's own face (#199, #125).
 *
 * Owner, 12-08: "the agents we select are still having different fallback
 * avatar in agent list why?". The /prompts row carries the looked-up
 * portrait in image_url, but the stored record that GET /agents/sync returns
 * holds image_url '' (or null) and an updated_at, so Demopage's
 * mergeSyncedAgents spread the newer record over the row and the card fell
 * through to the stock AgentPoster. The chat kept the right face because it
 * reads the idle clip in fillers, which the record does not carry.
 *
 * Demopage has no render harness, so the merge is cut from the source and
 * run on real rows; the merged row is then drawn by the real Agents overlay.
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import {render, screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';

jest.mock('../../assets/images/AgentPoster.png', () => 'agent-poster.png', {virtual: true});
jest.mock('../../components/footer', () => ({__esModule: true, default: () => null}));
jest.mock('../../components/navbar', () => ({__esModule: true, default: () => null}));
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
jest.mock('../../services/socialApi', () => ({__esModule: true, chatApi: {getPrompts: jest.fn()}}));
jest.mock('../../hooks/useAuthSession', () => ({
  __esModule: true,
  default: () => ({identity: {user_id: '10202'}}),
}));

import Agents from '../../components/Agent/Agents';

const SRC = fs
  .readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');
const START = '        const mergeSyncedAgents = async () => {';
const at = SRC.indexOf(START);
const MERGE = SRC.slice(at, SRC.indexOf('\n        };\n', at) + '\n        };\n'.length);

// Runs Demopage's own merge on `listed` with the given sync answer.
async function merge(listed, syncAgents) {
  const allAgents = listed.map((row) => ({...row}));
  const run = new Function(
    'allAgents', 'decryptedUserId', 'isGuestMode', 'session', 'chatApi', 'logger', 'console',
    `${MERGE}\nreturn mergeSyncedAgents();`,
  );
  await run(
    allAgents, '10202', false, {status: 'cloud'},
    {getAgentSync: async () => ({agents: syncAgents})},
    {log: () => {}}, {warn: () => {}},
  );
  return allAgents;
}

const PORTRAIT = '/uploads/avatars/a9ad5513b9e4_Bedtime_Story_Narrator.png';
const FILLERS = {idle: '/avatar/idle/359.mp4'};
// The /prompts row for prompt 359 (user 10202), portrait looked up by HARTOS.
const LISTED = {
  prompt_id: 359,
  name: 'Bedtime Story Narrator',
  teacher_avatar_id: 1000000041,
  image_url: PORTRAIT,
  fillers: FILLERS,
};
const STORED = {prompt_id: 359, name: 'Bedtime Story Narrator', teacher_avatar_id: 1000000041,
  updated_at: '2026-12-08T11:56:00'};

function drawn(rows) {
  render(
    <MemoryRouter>
      <Agents isOverlay predefinedAgents={rows} onAgentSelect={() => {}} onClose={() => {}} />
    </MemoryRouter>,
  );
}

test('the cut found the merge', () => {
  expect(at).toBeGreaterThan(-1);
  expect(MERGE).toContain('chatApi.getAgentSync()');
});

test.each([
  ['empty', ''],
  ['null', null],
])('a newer stored record with an %s image_url keeps the listed portrait on the card', async (_, stored) => {
  const rows = await merge([LISTED], [{...STORED, image_url: stored}]);
  drawn(rows);
  expect(screen.getByAltText('Bedtime Story Narrator').getAttribute('src')).toBe(PORTRAIT);
});

test('a newer stored record still wins on the values it holds, and fillers stay', async () => {
  const NEW_FACE = '/uploads/avatars/new_face.png';
  const rows = await merge([LISTED], [{...STORED, name: 'Bedtime Stories', image_url: NEW_FACE}]);
  expect(rows[0].name).toBe('Bedtime Stories');
  expect(rows[0].image_url).toBe(NEW_FACE);
  expect(rows[0].fillers).toEqual(FILLERS);
  expect(rows[0]._isSynced).toBe(true);
});
