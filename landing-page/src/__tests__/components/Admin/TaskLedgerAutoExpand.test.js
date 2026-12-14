/* eslint-disable */
/**
 * TaskLedgerPage (#204): a flow holding IN_PROGRESS or BLOCKED work opens
 * by itself the first time it appears.
 *
 * Since the session layer (Phase 5) the grouped view renders the flows of
 * each session (key `<prompt>__<session>__<flow>`), but the default-expand
 * effect walked only the prompt-level flow list (key `<prompt>__<flow>`),
 * so the flow the operator cares about stayed shut.  Found by
 * cypress/e2e/chat-resilience-2026-05.cy.js #204 on 2026-11-05: "Flow 1"
 * and "Flow 2" rendered, "Action 1" never did.
 */

import React from 'react';
import {render, screen, waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';

import TaskLedgerPage from '../../../pages/admin/TaskLedgerPage';

// The tasks the #204 Cypress test stubs: no session_id, so they share the
// one synthetic session; Flow 1 has the in-progress action.
const TASKS = [
  {id: 't1', task_id: 't1', agent_id: 'a1', owner_prompt_id: 'p1',
   description: 'Execute Action 1: lookup', status: 'COMPLETED'},
  {id: 't2', task_id: 't2', agent_id: 'a1', owner_prompt_id: 'p1',
   description: 'Execute Action 2: synthesize', status: 'IN_PROGRESS'},
  {id: 't3', task_id: 't3', agent_id: 'a1', owner_prompt_id: 'p1',
   description: 'Flow 2 / Action 1: post', status: 'PENDING'},
];

beforeEach(() => {
  global.fetch = jest.fn((url) => Promise.resolve({
    ok: true,
    json: () => Promise.resolve(url.includes('/ledger/tasks')
      ? {success: true, tasks: TASKS}
      : {success: true, stats: {}}),
  }));
  Element.prototype.scrollIntoView = jest.fn();
});

afterEach(() => {
  delete global.fetch;
  jest.restoreAllMocks();
});

describe('TaskLedgerPage default expand', () => {
  test('the flow with an in-progress action shows its actions without a click', async () => {
    render(
      <MemoryRouter initialEntries={['/admin/task-ledger']}>
        <TaskLedgerPage />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText('Execute Action 2: synthesize')).toBeInTheDocument();
    });
    // The whole flow opens, not only the in-progress row.
    expect(screen.getByText('Execute Action 1: lookup')).toBeInTheDocument();
  });

  test('a flow with only pending work stays collapsed', async () => {
    render(
      <MemoryRouter initialEntries={['/admin/task-ledger']}>
        <TaskLedgerPage />
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByText(/Flow 2/)).toBeInTheDocument();
    });
    expect(screen.queryByText('Flow 2 / Action 1: post')).not.toBeInTheDocument();
  });

  // The prompt, session and flow levels each open by themselves on the
  // same rule: some task is IN_PROGRESS or BLOCKED, in any letter case.
  // If one level kept a rule of its own (only IN_PROGRESS, exact case,
  // or one that also takes PENDING/COMPLETED), a row below changes.
  test('prompt, session and flow open on the same live-work rule', async () => {
    const tasks = [
      // Prompt p9: sess_live holds lower-case blocked work in Flow 1 and
      // only pending work in Flow 2; sess_done holds only completed work
      // in Flow 3.
      {task_id: 'b1', title: 'Blocked action', status: 'blocked',
       agent_id: 'a9', recipe_prompt_id: 'p9', session_id: 'sess_live',
       recipe_flow_id: 1, recipe_action_id: 1},
      {task_id: 'b2', title: 'Pending action', status: 'PENDING',
       agent_id: 'a9', recipe_prompt_id: 'p9', session_id: 'sess_live',
       recipe_flow_id: 2, recipe_action_id: 1},
      {task_id: 'b3', title: 'Done action', status: 'COMPLETED',
       agent_id: 'a9', recipe_prompt_id: 'p9', session_id: 'sess_done',
       recipe_flow_id: 3, recipe_action_id: 1},
      // Prompt p8: nothing live anywhere.
      {task_id: 'b4', title: 'Idle action', status: 'PENDING',
       agent_id: 'a8', recipe_prompt_id: 'p8', session_id: 'sess_idle',
       recipe_flow_id: 1, recipe_action_id: 1},
    ];
    global.fetch = jest.fn((url) => Promise.resolve({
      ok: true,
      json: () => Promise.resolve(url.includes('/ledger/tasks')
        ? {success: true, tasks}
        : {success: true, stats: {}}),
    }));

    render(
      <MemoryRouter initialEntries={['/admin/task-ledger']}>
        <TaskLedgerPage />
      </MemoryRouter>
    );

    // Prompt, session and flow all opened for lower-case 'blocked'.
    await waitFor(() => {
      expect(screen.getByText('Blocked action')).toBeInTheDocument();
    });
    // Flow level: Flow 2 shows its header but stays shut on pending work.
    expect(screen.getByText(/Flow 2/)).toBeInTheDocument();
    expect(screen.queryByText('Pending action')).not.toBeInTheDocument();
    // Session level: sess_done shows its header but stays shut, so its
    // Flow 3 header never renders.
    expect(screen.getByText('session=sess_done')).toBeInTheDocument();
    expect(screen.queryByText(/Flow 3/)).not.toBeInTheDocument();
    expect(screen.queryByText('Done action')).not.toBeInTheDocument();
    // Prompt level: p8 stays shut, so its session row never renders.
    expect(screen.queryByText('session=sess_idle')).not.toBeInTheDocument();
    expect(screen.queryByText('Idle action')).not.toBeInTheDocument();
  });
});
