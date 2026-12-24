/**
 * ActivityHub shows what HARTOS answers for compute status, community
 * impact, active challenges and the streak.
 *
 * socialApi is built on services/axiosFactory, whose response interceptor
 * returns the BODY.  HARTOS answers all four routes with api_common._ok,
 * {success, data}, so the payload is `body.data`.  ActivityHub read
 * `res.data.data`, i.e. `.data` of the payload itself: the streak chip,
 * the compute chip and the challenges never showed, and the hive line
 * always said 0.
 */

import {render, screen, waitFor} from '@testing-library/react';
import React from 'react';
import {MemoryRouter} from 'react-router-dom';

jest.mock('../../../../services/socialApi', () => ({
  gamesApi: {list: jest.fn(), quickMatch: jest.fn()},
  computeApi: {
    status: jest.fn(),
    communityImpact: jest.fn(),
    optIn: jest.fn(),
    optOut: jest.fn(),
  },
  challengesApi: {list: jest.fn()},
  resonanceApi: {getStreak: jest.fn()},
}));

jest.mock('../../../../contexts/SocialContext', () => ({
  useSocial: () => ({currentUser: {id: 'u1'}}),
}));

const ActivityHub =
  require('../../../../components/Social/ActivityHub/ActivityHub').default;
const {
  gamesApi,
  computeApi,
  challengesApi,
  resonanceApi,
} = require('../../../../services/socialApi');

beforeEach(() => {
  // The bodies axiosFactory hands back, in the shape HARTOS's _ok writes:
  // api_games.py compute_status / compute_community_impact,
  // api_gamification.py list_challenges / resonance_streak.
  gamesApi.list.mockResolvedValue({success: true, data: []});
  computeApi.status.mockResolvedValue({
    success: true,
    data: {
      opted_in: true, node_active: true, contribution_score: 3,
      visibility_tier: 'featured', gpu_hours_served: 2.5,
      total_inferences: 42, energy_kwh: 0.1,
    },
  });
  computeApi.communityImpact.mockResolvedValue({
    success: true,
    data: {
      active_nodes: 7, total_gpu_hours: 12.0, total_inferences: 99,
      total_energy_kwh: 1.5, total_agents_hosted: 4,
    },
  });
  challengesApi.list.mockResolvedValue({
    success: true,
    data: [
      {id: 'ch-1', name: 'Daily Spark', challenge_type: 'daily'},
    ],
  });
  resonanceApi.getStreak.mockResolvedValue({
    success: true,
    data: {streak_days: 5, streak_best: 9, last_active_date: '2026-12-14'},
  });
});

afterEach(() => jest.clearAllMocks());

function renderHub() {
  return render(
    <MemoryRouter initialEntries={['/social/hub']}>
      <ActivityHub />
    </MemoryRouter>
  );
}

test('the streak from /resonance/streak is shown', async () => {
  renderHub();
  expect(await screen.findByText('5-day streak!')).toBeInTheDocument();
});

test('compute status from /compute/status is shown', async () => {
  renderHub();
  expect(
    await screen.findByText('Compute active — 42 inferences served')
  ).toBeInTheDocument();
  expect(screen.getByText(/Active — featured/)).toBeInTheDocument();
  expect(screen.getByText('2.5')).toBeInTheDocument();
});

test('the hive line uses /compute/community-impact', async () => {
  renderHub();
  await waitFor(() => {
    expect(screen.getByText(/^Hive:/).textContent)
      .toBe('Hive: 7 nodes, 12 GPU-hours, 99 inferences');
  });
});

test('active challenges from /challenges are listed', async () => {
  renderHub();
  expect(await screen.findByText('Daily Spark')).toBeInTheDocument();
  expect(screen.getByText('1 active challenge')).toBeInTheDocument();
  expect(
    screen.queryByText('No active challenges. Check back soon!')
  ).not.toBeInTheDocument();
});
