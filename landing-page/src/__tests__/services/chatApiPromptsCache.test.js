/**
 * chatApi.getPrompts reads the agent list through the page's one cache
 * (services/apiCache), with the real socialApi and factory, stubbed only at
 * the wire (testSupport/axiosWire).
 *
 * Measured 13 Dec on the installed app: one agent switch read GET /prompts
 * 2-6 times; the chat client was made with cache: false, so no caller ever
 * shared a read (owner: "understand why we need redudant calls and why it's
 * not cached").  #230 must not come back: a re-read that has to see an agent
 * built since (All Agents opened) asks the server, not the cache.
 */

import {apiCache} from '../../services/apiCache';
import {chatApi, mailerApi} from '../../services/socialApi';

import axios from 'axios';

jest.mock('axios', () =>
  jest.requireActual('../../testSupport/axiosWire').wireAxios()
);

let listed;
const asked = (path) => axios.get.mock.calls.filter(([url]) => new URL(url).pathname === path).length;

beforeEach(() => {
  jest.clearAllMocks();
  apiCache.clearAll();
  localStorage.clear();
  listed = [{prompt_id: 1, name: 'Personalised Learning'}];
  axios.get.mockImplementation(() => Promise.resolve({status: 200, data: {prompts: [...listed]}}));
  axios.post.mockImplementation(() => Promise.resolve({status: 200, data: {ok: true}}));
});

test('every caller of one switch shares one read of the list', async () => {
  // Agent.js, Demopage and NunbaChatProvider each ask on a switch.
  await Promise.all([chatApi.getPrompts('10202'), chatApi.getPrompts('10202'), chatApi.getPrompts('10202')]);
  await chatApi.getPrompts('10202');
  expect(asked('/prompts')).toBe(1);
});

test('another user gets their own list', async () => {
  await chatApi.getPrompts('10202');
  await chatApi.getPrompts('guest');
  expect(asked('/prompts')).toBe(2);
});

test('#230: a fresh read asks the server and the agent built since is in it', async () => {
  await chatApi.getPrompts('10202');
  listed.push({prompt_id: 2, name: 'Face Test Kept'});
  const res = await chatApi.getPrompts('10202', {fresh: true});
  expect(res.prompts.map((a) => a.name)).toContain('Face Test Kept');
  expect(asked('/prompts')).toBe(2);
  // ... and the next ordinary read is answered with that list, not the old one.
  const next = await chatApi.getPrompts('10202');
  expect(next.prompts.map((a) => a.name)).toContain('Face Test Kept');
  expect(asked('/prompts')).toBe(2);
});

test('forgetPrompts (the end of a build) makes the next read ask the server', async () => {
  await chatApi.getPrompts('10202');
  chatApi.forgetPrompts();
  await chatApi.getPrompts('10202');
  expect(asked('/prompts')).toBe(2);
});

test('moving guest agents to an account drops the cached list once the server has them', async () => {
  await chatApi.getPrompts('10202');
  await chatApi.migrateAgents({from: 'guest', to: '10202'});
  await chatApi.getPrompts('10202');
  expect(asked('/prompts')).toBe(2);
});

test('saving the prompt list drops the cached list once the server has it', async () => {
  await chatApi.getPrompts('10202');
  await mailerApi.createPromptList({listprompts: []});
  await chatApi.getPrompts('10202');
  expect(asked('/prompts')).toBe(2);
});

test("the chat client's other reads stay uncached (status polls, health)", async () => {
  await chatApi.llmStatus();
  await chatApi.llmStatus();
  await chatApi.health();
  await chatApi.health();
  expect(asked('/api/llm/status')).toBe(2);
  expect(asked('/backend/health')).toBe(2);
});

// rv_278 M2: a read that was out when the list was dropped answers with what the server held
// before the change; it must not be stored over the next reader's list.
test('a read out when the list is dropped is not stored when it lands', async () => {
  let release;
  axios.get.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
  const early = chatApi.getPrompts('10202'); // out before the build finished
  while (!release) await new Promise((resolve) => setTimeout(resolve, 0)); // it reached the wire
  chatApi.forgetPrompts(); // the build finished
  listed.push({prompt_id: 2, name: 'Face Test Kept'});
  release({status: 200, data: {prompts: [{prompt_id: 1, name: 'Personalised Learning'}]}});
  await early;
  const next = await chatApi.getPrompts('10202');
  expect(next.prompts.map((a) => a.name)).toContain('Face Test Kept');
  expect(asked('/prompts')).toBe(2);
});

// An agent's chat rows (GET /conversation) through the same cache: the loads of one switch
// share one read (measured 13 Dec: 2-5 reads a switch), an open asks the server again
// (forgetServerHistory, rv_278 C1), and a page before a date is its own entry.
describe('chatApi.getConversation', () => {
  const page = {user_id: '10202', topic: 'agent_54', limit: 100};
  const rowsAsked = () => axios.get.mock.calls.map(([url]) => new URL(url))
    .filter((u) => u.pathname === '/conversation');

  beforeEach(() => {
    axios.get.mockImplementation((url) => Promise.resolve({status: 200,
      data: new URL(url).pathname === '/conversation' ? [{conv_id: 1, request: 'hi', response: 'Hello!'}] : {}}));
  });

  test('the loads of one switch share one read', async () => {
    await Promise.all([chatApi.getConversation(page), chatApi.getConversation(page),
      chatApi.getConversation(page)]);
    await chatApi.getConversation(page);
    expect(rowsAsked()).toHaveLength(1);
    expect(Object.fromEntries(rowsAsked()[0].searchParams)).toEqual(
      {user_id: '10202', topic: 'agent_54', limit: '100'});
  });

  test("forgetServerHistory (an open, a saved turn) makes the agent's next read ask the server", async () => {
    const {forgetServerHistory} = require('../../utils/serverChatHistory');
    await chatApi.getConversation(page);
    forgetServerHistory(54);
    await chatApi.getConversation(page);
    expect(rowsAsked()).toHaveLength(2);
  });

  test('a page before a date is read on its own', async () => {
    await chatApi.getConversation(page);
    await chatApi.getConversation({...page, before: '2026-12-01T03:20:00+00:00'});
    expect(rowsAsked().map((u) => u.searchParams.get('before'))).toEqual(
      [null, '2026-12-01T03:20:00+00:00']);
  });

  test('a failed read shows no banner and is not kept', async () => {
    const banner = jest.fn();
    window.addEventListener('hevolve:api-error', banner);
    axios.get.mockImplementationOnce(() => Promise.reject(new Error('offline')));
    await expect(chatApi.getConversation(page)).rejects.toBeTruthy();
    await chatApi.getConversation(page);
    expect(rowsAsked()).toHaveLength(2);
    expect(banner).not.toHaveBeenCalled();
    window.removeEventListener('hevolve:api-error', banner);
  });
});
