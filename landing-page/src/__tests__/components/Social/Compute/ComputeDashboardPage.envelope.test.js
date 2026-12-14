/**
 * ComputeDashboardPage shows what HARTOS answers for compute status,
 * personal impact and community impact.
 *
 * socialApi is built on services/axiosFactory, whose response interceptor
 * returns the BODY.  HARTOS answers all three routes with api_common._ok,
 * {success, data}, so the payload is `body.data`.  The page read
 * `res.data.data`, i.e. `.data` of the payload itself: an opted-in user
 * saw "Off" and the enable banner, every stat was 0, and the hive was
 * "powered by 0 contributors".
 */

import {render, screen} from '@testing-library/react';
import React from 'react';

jest.mock('../../../../services/socialApi', () => ({
  computeApi: {
    status: jest.fn(),
    impact: jest.fn(),
    communityImpact: jest.fn(),
    optIn: jest.fn(),
    optOut: jest.fn(),
  },
  resonanceApi: {},
}));

jest.mock('../../../../contexts/SocialContext', () => ({
  useSocial: () => ({currentUser: {id: 'u1'}}),
}));

const ComputeDashboardPage =
  require('../../../../components/Social/Compute/ComputeDashboardPage').default;
const {computeApi} = require('../../../../services/socialApi');

beforeEach(() => {
  // The bodies axiosFactory hands back, in the shape HARTOS's _ok writes:
  // api_games.py compute_status, compute_impact, compute_community_impact.
  computeApi.status.mockResolvedValue({
    success: true,
    data: {
      opted_in: true, node_active: true, contribution_score: 17,
      visibility_tier: 'featured', gpu_hours_served: 2.5,
      total_inferences: 42, energy_kwh: 0.1,
    },
  });
  computeApi.impact.mockResolvedValue({
    success: true,
    data: {
      gpu_hours: 3.25, inferences: 321, energy_kwh: 0.4, spark_earned: 55,
      agent_count: 2, contribution_score: 17, visibility_tier: 'featured',
    },
  });
  computeApi.communityImpact.mockResolvedValue({
    success: true,
    data: {
      active_nodes: 7, total_gpu_hours: 12.0, total_inferences: 99,
      total_energy_kwh: 1.5, total_agents_hosted: 4,
    },
  });
});

afterEach(() => jest.clearAllMocks());

test('an opted-in user sees sharing as active, from /compute/status', async () => {
  render(<ComputeDashboardPage />);
  expect(await screen.findByText('Compute sharing active')).toBeInTheDocument();
  expect(screen.getByText('Active')).toBeInTheDocument();
  expect(screen.queryByText('Off')).not.toBeInTheDocument();
  expect(screen.getByText('featured')).toBeInTheDocument();
  expect(screen.getByText(/Contribution score:\s*17/)).toBeInTheDocument();
});

test('personal stats come from /compute/impact', async () => {
  render(<ComputeDashboardPage />);
  expect(await screen.findByText('3.3')).toBeInTheDocument();
  expect(screen.getByText('321')).toBeInTheDocument();
  expect(screen.getByText('55')).toBeInTheDocument();
});

test('the hive card comes from /compute/community-impact', async () => {
  render(<ComputeDashboardPage />);
  expect(
    await screen.findByText(/powered by 7\s+contributors/)
  ).toBeInTheDocument();
  expect(screen.getByText('99')).toBeInTheDocument();
});
