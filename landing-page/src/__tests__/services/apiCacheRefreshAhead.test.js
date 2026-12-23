/**
 * One cache, refreshed ahead, its TTL only evicting: through a real client of
 * services/axiosFactory, stubbed only at the wire (testSupport/axiosWire).
 *
 * Owner 2026-12-13: "understand why we need redudant calls and why it's not
 * cached in a variable or something from each source with a TTL", then "the
 * redudant call avoidance collapsing via cache and ttl shd be proiactively
 * refreshing stale agents before TTL by design so that TTL is only for
 * eviction of old stale data , new data is persisted before TTL expiry
 * ideally, tie them togather so that they are not seperate things".
 * Measured that day: one agent switch read GET /prompts 2-6 times.
 *
 * /prompts has a 60 s TTL: fresh to 45 s, served and renewed to 60 s, gone after.
 */

import {apiCache} from '../../services/apiCache';
import {createApiClient} from '../../services/axiosFactory';

import axios from 'axios';

jest.mock('axios', () =>
  jest.requireActual('../../testSupport/axiosWire').wireAxios()
);

const BASE = 'http://localhost:5000';
let now = 1_000_000;
let answer = 1;

const reads = () => axios.get.mock.calls.filter(([url]) => url.includes('/prompts')).length;
// Let a background refresh's promise chain settle.
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

beforeEach(() => {
  jest.clearAllMocks();
  apiCache.clearAll();
  localStorage.clear();
  now = 1_000_000;
  answer = 1;
  jest.spyOn(Date, 'now').mockImplementation(() => now);
  axios.get.mockImplementation(() => Promise.resolve({status: 200, data: {prompts: [], n: answer++}}));
});

afterEach(() => jest.restoreAllMocks());

const client = () => createApiClient(BASE);
const getPrompts = (c) => c.get('/prompts', {params: {user_id: '10202'}});

test('before the refresh point a read is answered from the cache, with no request', async () => {
  const c = client();
  expect((await getPrompts(c)).n).toBe(1);
  now += 44_000;
  expect((await getPrompts(c)).n).toBe(1);
  expect(reads()).toBe(1);
});

test('reads from the cache do not push its refresh point back', async () => {
  // Each cached answer used to be stored again with a new time, so a list read every
  // 30 s was never refreshed at all.
  const c = client();
  await getPrompts(c);
  now += 30_000;
  await getPrompts(c);
  now += 16_000; // 46 s after the server's answer, 16 s after the last read
  await getPrompts(c);
  await settle();
  expect(reads()).toBe(2);
});

test('between the refresh point and the TTL a read is answered at once AND renewed in the background', async () => {
  const c = client();
  await getPrompts(c);
  now += 50_000;
  // Served the held copy, without waiting for the server ...
  expect((await getPrompts(c)).n).toBe(1);
  await settle();
  // ... and the server was asked once, in the background.
  expect(reads()).toBe(2);
  // The renewed copy is fresh from its renewal: past the first TTL, no request, the new answer.
  now += 30_000;
  expect((await getPrompts(c)).n).toBe(2);
  expect(reads()).toBe(2);
});

test('many reads in the refresh window renew the entry once', async () => {
  const c = client();
  await getPrompts(c);
  now += 50_000;
  await Promise.all([getPrompts(c), getPrompts(c), getPrompts(c)]);
  await getPrompts(c);
  await settle();
  expect(reads()).toBe(2);
});

test('after the TTL the entry is gone and the read waits for the server', async () => {
  const c = client();
  await getPrompts(c);
  now += 61_000;
  expect((await getPrompts(c)).n).toBe(2);
  expect(reads()).toBe(2);
});

test('concurrent identical reads join one request', async () => {
  const c = client();
  const [a, b, d] = await Promise.all([getPrompts(c), getPrompts(c), getPrompts(c)]);
  expect([a.n, b.n, d.n]).toEqual([1, 1, 1]);
  expect(reads()).toBe(1);
});

test('two clients of the factory share the one cache', async () => {
  await getPrompts(client());
  await getPrompts(client());
  expect(reads()).toBe(1);
});

test('a failed background refresh keeps the copy to its TTL and says nothing', async () => {
  const banner = jest.fn();
  window.addEventListener('hevolve:api-error', banner);
  const c = client();
  await getPrompts(c);
  now += 50_000;
  axios.get.mockImplementationOnce(() => Promise.reject(new Error('offline')));
  expect((await getPrompts(c)).n).toBe(1);
  await settle();
  expect(banner).not.toHaveBeenCalled();
  // Still served in the window, and the next read in it tries the refresh again.
  expect((await getPrompts(c)).n).toBe(1);
  await settle();
  expect(reads()).toBe(3);
  window.removeEventListener('hevolve:api-error', banner);
});

test('a read with cache: false still goes to the server every time', async () => {
  const c = client();
  await c.get('/prompts', {params: {user_id: '10202'}, cache: false});
  await c.get('/prompts', {params: {user_id: '10202'}, cache: false});
  expect(reads()).toBe(2);
});

test('a background refresh that was out when the entry was dropped is not stored (rv_278 M2)', async () => {
  const c = client();
  await getPrompts(c); // n: 1
  now += 50_000;
  let release;
  axios.get.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
  await getPrompts(c); // served the copy; the refresh is out
  while (!release) await settle();
  apiCache.invalidate(/:GET:\/prompts:/); // an agent was built meanwhile
  release({status: 200, data: {prompts: [], n: 'from before the change'}});
  await settle();
  // The next read asks the server, not the refresh's old answer.
  expect((await getPrompts(c)).n).not.toBe('from before the change');
  expect(reads()).toBe(3);
});
