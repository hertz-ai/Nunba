/**
 * Task #112 (owner, PA-041): the floating window ("Nanba") showed the
 * "Network glitch" toast again and again.
 *
 * "Network glitch" is ApiErrorBanner's text for status 0: a request that got
 * no answer at all (an axios timeout, no connection).  The request the
 * floating window repeats is SocialContext's unread poll (fetchUnread, every
 * 30 s).  The banner's dedup window is 5 s, so while the server did not
 * answer, every tick of the poll raised the toast again.
 *
 * The toast must come once per outage: the first unanswered request says it,
 * the next ones on the same path stay quiet until that path answers again.
 * An answer ends the outage, and the next unanswered request says it again.
 *
 * These drive the real axiosFactory interceptor (the one place that raises
 * the banner) with axios's network replaced by an adapter.
 */
import {render, act} from '@testing-library/react';
import axios from 'axios';
import React from 'react';

jest.mock('../../services/realtimeService', () => ({
  __esModule: true,
  default: {on: jest.fn(() => jest.fn()), off: jest.fn()},
}));

const BANNER = 'hevolve:api-error';

// Path ending -> how the fake network treats it: 'none' (no answer, as an
// axios timeout), a status number, or absent (200).
let routes = {};
let requested = [];

function noAnswer(config) {
  const err = new Error('timeout of 15000ms exceeded');
  err.code = 'ECONNABORTED';
  err.config = config;
  return Promise.reject(err);
}

function fakeNetwork(config) {
  const url = (config.baseURL || '') + (config.url || '');
  requested.push(url);
  const key = Object.keys(routes).find((p) => url.endsWith(p));
  const how = key ? routes[key] : 200;
  if (how === 'none') return noAnswer(config);
  const response = {status: how, statusText: String(how), data: {}, headers: {}, config};
  if (how >= 200 && how < 300) return Promise.resolve(response);
  const err = new Error(`Request failed with status code ${how}`);
  err.config = config;
  err.response = response;
  return Promise.reject(err);
}

// createApiClient copies axios.defaults when a client is made, so the fake
// network goes in before any module that creates one is loaded.
axios.defaults.adapter = fakeNetwork;
const {createApiClient} = require('../../services/axiosFactory');
const {SocialProvider} = require('../../contexts/SocialContext');

let banners;
const onBanner = (ev) => banners.push(ev.detail);
const bannersFor = (end) => banners.filter((b) => b.path.endsWith(end));

beforeEach(() => {
  banners = [];
  routes = {};
  requested = [];
  localStorage.clear();
  window.addEventListener(BANNER, onBanner);
});

afterEach(() => {
  window.removeEventListener(BANNER, onBanner);
  jest.useRealTimers();
});

async function settle(promise) {
  try {
    await promise;
  } catch (_) {
    // the callers handle the rejection; these tests watch the banner
  }
}

// Each test below uses its own path: the outage a path is in outlives a test.
const client = createApiClient('http://localhost:5000', {cache: false});

describe('a request that gets no answer says "Network glitch" once per outage', () => {
  test('three unanswered requests on one path raise the banner once', async () => {
    routes = {'/t112/poll-a': 'none'};
    await settle(client.get('/t112/poll-a'));
    await settle(client.get('/t112/poll-a'));
    await settle(client.get('/t112/poll-a'));
    expect(bannersFor('/t112/poll-a')).toHaveLength(1);
    expect(bannersFor('/t112/poll-a')[0]).toMatchObject({status: 0, method: 'GET'});
  });

  test('an answer ends the outage; the next unanswered request says it again', async () => {
    routes = {'/t112/poll-b': 'none'};
    await settle(client.get('/t112/poll-b'));
    await settle(client.get('/t112/poll-b'));
    routes = {}; // the server answers again
    await settle(client.get('/t112/poll-b'));
    routes = {'/t112/poll-b': 'none'}; // a new outage
    await settle(client.get('/t112/poll-b'));
    await settle(client.get('/t112/poll-b'));
    expect(bannersFor('/t112/poll-b')).toHaveLength(2);
  });

  test('a server error is an answer: it is said, and it ends the no-answer outage', async () => {
    routes = {'/t112/poll-c': 'none'};
    await settle(client.get('/t112/poll-c'));
    routes = {'/t112/poll-c': 500};
    await settle(client.get('/t112/poll-c'));
    routes = {'/t112/poll-c': 'none'};
    await settle(client.get('/t112/poll-c'));
    expect(bannersFor('/t112/poll-c').map((b) => b.status)).toEqual([0, 500, 0]);
  });

  test('another path with no answer is said on its own', async () => {
    routes = {'/t112/poll-d': 'none', '/t112/poll-e': 'none'};
    await settle(client.get('/t112/poll-d'));
    await settle(client.get('/t112/poll-e'));
    await settle(client.get('/t112/poll-d'));
    expect(bannersFor('/t112/poll-d')).toHaveLength(1);
    expect(bannersFor('/t112/poll-e')).toHaveLength(1);
  });

  test('a silenced request is not said and does not use up the outage\'s one toast', async () => {
    routes = {'/t112/poll-f': 'none'};
    await settle(client.get('/t112/poll-f', {silentError: true}));
    await settle(client.get('/t112/poll-f'));
    expect(bannersFor('/t112/poll-f')).toHaveLength(1);
  });
});

function fakeJwt() {
  const payload = btoa(JSON.stringify({user_id: '10202', username: 'owner', role: 'flat',
    exp: Math.floor(Date.now() / 1000) + 3600}));
  return `e30.${payload}.sig`;
}

// Settles the requests in flight (fake timers on: used by the poll test only).
async function flush() {
  for (let i = 0; i < 10; i += 1) {
    // eslint-disable-next-line no-await-in-loop
    await act(async () => { jest.advanceTimersByTime(0); await Promise.resolve(); });
  }
}

describe('the trigger: the floating window\'s 30 s unread poll', () => {
  test('a poll that gets no answer for three ticks raises the banner once', async () => {
    jest.useFakeTimers();
    localStorage.setItem('access_token', fakeJwt());
    routes = {'/api/social/notifications': 'none'};
    const view = render(<SocialProvider><div /></SocialProvider>);
    await flush(); // the mount-time read
    for (let tick = 0; tick < 3; tick += 1) {
      // eslint-disable-next-line no-await-in-loop
      await act(async () => { jest.advanceTimersByTime(30000); });
      // eslint-disable-next-line no-await-in-loop
      await flush();
    }
    view.unmount();
    // The poll really ran: the mount read and three ticks, four requests.
    expect(requested.filter((u) => u.endsWith('/api/social/notifications'))).toHaveLength(4);
    expect(bannersFor('/api/social/notifications')).toHaveLength(1);
  });
});
