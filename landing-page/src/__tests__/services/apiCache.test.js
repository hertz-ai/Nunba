/**
 * apiCache.test.js — Unit tests for the smart API cache with TTL, stale-while-revalidate,
 * LRU eviction, public cache, request deduplication, and mutation invalidation.
 */
import {apiCache} from '../../services/apiCache';

beforeEach(() => {
  apiCache.clearAll();
  apiCache.clearPublic();
  localStorage.clear();
  jest.restoreAllMocks();
});

// ── buildKey ──────────────────────────────────────────────────────────────
describe('apiCache.buildKey', () => {
  it('builds a key with anon scope when no token in localStorage', () => {
    const key = apiCache.buildKey({method: 'get', url: '/posts'});
    expect(key).toMatch(/^anon:GET:\/posts:/);
  });

  it('includes sorted params in the key', () => {
    const key = apiCache.buildKey({
      method: 'get',
      url: '/posts',
      params: {b: 2, a: 1},
    });
    expect(key).toContain('"a":1');
    expect(key).toContain('"b":2');
  });

  it('uses user scope hash when token exists', () => {
    localStorage.setItem(
      'access_token',
      'header.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signature'
    );
    const key = apiCache.buildKey({method: 'get', url: '/posts'});
    expect(key).not.toMatch(/^anon:/);
    expect(key).toMatch(/^[^:]+:GET:\/posts:/);
  });

  // #254: a Hevolve (Kong) login is opaque, no dots.  Every cloud account
  // got the same scope, so a second sign-in was served the first account's
  // cached /auth/me and the Feed named the first account.
  it('gives two opaque logins two scopes', () => {
    localStorage.setItem('access_token', 'opaqueloginofaccountx0000000000a');
    const keyX = apiCache.buildKey({method: 'get', url: '/auth/me'});
    localStorage.setItem('access_token', 'opaqueloginofaccounty0000000000b');
    const keyY = apiCache.buildKey({method: 'get', url: '/auth/me'});
    expect(keyX).not.toMatch(/^anon:/);
    expect(keyX).not.toEqual(keyY);
  });

  it('uses pub prefix when _publicScope is true', () => {
    const key = apiCache.buildKey({
      method: 'get',
      url: '/posts',
      _publicScope: true,
    });
    expect(key).toMatch(/^pub:GET:\/posts:/);
  });

  it('defaults method to GET when not specified', () => {
    const key = apiCache.buildKey({url: '/feed'});
    expect(key).toContain(':GET:');
  });

  it('produces different keys for different URLs', () => {
    const key1 = apiCache.buildKey({url: '/posts'});
    const key2 = apiCache.buildKey({url: '/users'});
    expect(key1).not.toEqual(key2);
  });

  it('produces different keys for different params', () => {
    const key1 = apiCache.buildKey({url: '/posts', params: {page: 1}});
    const key2 = apiCache.buildKey({url: '/posts', params: {page: 2}});
    expect(key1).not.toEqual(key2);
  });
});

// ── get / set (user-scoped cache) ─────────────────────────────────────────
describe('apiCache.get / set', () => {
  it('returns null for a cache miss', () => {
    expect(apiCache.get('nonexistent')).toBeNull();
  });

  it('returns fresh data after set', () => {
    apiCache.set('key1', {id: 1}, '/posts');
    const result = apiCache.get('key1');
    expect(result).not.toBeNull();
    expect(result.data).toEqual({id: 1});
    expect(result.stale).toBe(false);
  });

  it('overwrites existing cache entry', () => {
    apiCache.set('key1', {id: 1}, '/posts');
    apiCache.set('key1', {id: 2}, '/posts');
    const result = apiCache.get('key1');
    expect(result.data).toEqual({id: 2});
  });
});

// ── TTL expiry: refresh ahead, TTL only evicts ────────────────────────────
// Owner 2026-12-13: "proiactively refreshing stale agents before TTL by design so that
// TTL is only for eviction of old stale data".  Fresh until 0.75 of the TTL, then served
// and renewed (stale: true) until the TTL, then evicted.  It was fresh to 1x, stale to 2x.
describe('TTL expiry', () => {
  it('returns stale data between the refresh point (0.75x) and the TTL, to be renewed', () => {
    const baseTime = 1000000;
    let currentTime = baseTime;
    jest.spyOn(Date, 'now').mockImplementation(() => currentTime);

    apiCache.set('ttl-test', {val: 'stale'}, '/posts'); // /posts = 60s TTL

    // 50s: past the 45s refresh point, short of the 60s TTL
    currentTime = baseTime + 50_000;
    const result = apiCache.get('ttl-test');
    expect(result).not.toBeNull();
    expect(result.stale).toBe(true);
    expect(result.data).toEqual({val: 'stale'});
  });

  it('evicts data at its TTL (no longer kept to 2x)', () => {
    const baseTime = 1000000;
    let currentTime = baseTime;
    jest.spyOn(Date, 'now').mockImplementation(() => currentTime);

    apiCache.set('ttl-evict', {val: 'old'}, '/posts');

    currentTime = baseTime + 60_000;
    expect(apiCache.get('ttl-evict')).toBeNull();
    // and it is gone, not merely hidden
    currentTime = baseTime;
    expect(apiCache.get('ttl-evict')).toBeNull();
  });

  it('returns fresh data before the refresh point', () => {
    const baseTime = 1000000;
    let currentTime = baseTime;
    jest.spyOn(Date, 'now').mockImplementation(() => currentTime);

    apiCache.set('ttl-fresh', {val: 'fresh'}, '/posts');

    // 44s (< 45s = 0.75 x 60s)
    currentTime = baseTime + 44_000;
    const result = apiCache.get('ttl-fresh');
    expect(result).not.toBeNull();
    expect(result.stale).toBe(false);
    expect(result.data).toEqual({val: 'fresh'});
  });

  it('a renewed entry is fresh again from its renewal', () => {
    const baseTime = 1000000;
    let currentTime = baseTime;
    jest.spyOn(Date, 'now').mockImplementation(() => currentTime);

    apiCache.set('ttl-renew', {val: 1}, '/posts');
    currentTime = baseTime + 50_000; // refresh window
    expect(apiCache.get('ttl-renew').stale).toBe(true);
    apiCache.set('ttl-renew', {val: 2}, '/posts'); // the background refresh answered
    currentTime = baseTime + 90_000; // past the first TTL, 40s after the renewal
    expect(apiCache.get('ttl-renew')).toEqual({data: {val: 2}, stale: false});
  });
});

// ── The agent list and the chat history: their TTLs and their drop ──────
describe('/prompts and /conversation', () => {
  it('each has a 60s TTL rule', () => {
    expect(apiCache.getTTL('http://localhost:5000/prompts')).toBe(60_000);
    expect(apiCache.getTTL('/conversation?user_id=1&topic=agent_54&limit=100')).toBe(60_000);
  });

  it('invalidate drops the matching entries and keeps the rest', () => {
    const prompts = apiCache.buildKey({url: '/prompts', params: {user_id: '10202'}});
    const feed = apiCache.buildKey({url: '/feed'});
    apiCache.set(prompts, {prompts: []}, '/prompts');
    apiCache.set(feed, {feed: []}, '/feed');
    apiCache.invalidate(/:GET:\/prompts:/);
    expect(apiCache.get(prompts)).toBeNull();
    expect(apiCache.get(feed)).not.toBeNull();
  });

  it('invalidate drops a read in flight, so the next read asks the server again', async () => {
    let calls = 0;
    const read = () => {
      calls++;
      return new Promise((resolve) => setTimeout(() => resolve(calls), 0));
    };
    const key = apiCache.buildKey({url: '/prompts', params: {user_id: '1'}});
    const first = apiCache.dedupFetch(key, read);
    apiCache.invalidate(/:GET:\/prompts:/);
    const second = apiCache.dedupFetch(key, read);
    expect(second).not.toBe(first);
    await Promise.all([first, second]);
    expect(calls).toBe(2);
    // Both settled: the slot is free again.
    const third = apiCache.dedupFetch(key, read);
    await third;
    expect(calls).toBe(3);
  });

  it('a read owns its slot until invalidate drops it (rv_278 M2: its answer is then not stored)', async () => {
    let release;
    let ownsOld;
    const key = 'anon:GET:/prompts:{}';
    const read = apiCache.dedupFetch(key, (owns) => {
      ownsOld = owns;
      return new Promise((resolve) => { release = resolve; });
    });
    expect(ownsOld()).toBe(true);
    apiCache.invalidate(/:GET:\/prompts:/);
    expect(ownsOld()).toBe(false);
    // A newer read of the key does not give the old read its slot back.
    let ownsNewer;
    const newer = apiCache.dedupFetch(key, (owns) => { ownsNewer = owns; return Promise.resolve('n'); });
    expect(ownsOld()).toBe(false);
    expect(ownsNewer()).toBe(true);
    release('old');
    await Promise.all([read, newer]);
    expect(ownsNewer()).toBe(false); // settled: nobody holds it
  });

  it('owns is a function, so it survives axios copying the request options (rv_278 N1)', () => {
    let ownsOf;
    apiCache.dedupFetch('anon:GET:/x:{}', (owns) => { ownsOf = owns; return Promise.resolve(1); });
    // What axios mergeConfig does to an unknown plain-object option: a copy.
    const copied = {...{_owns: ownsOf}};
    expect(typeof copied._owns).toBe('function');
    expect(copied._owns).toBe(ownsOf);
  });

  it("a dropped read's settling leaves the newer read in flight joinable", async () => {
    let release;
    const slow = () => new Promise((resolve) => { release = resolve; });
    const key = 'anon:GET:/prompts:{}';
    const old = apiCache.dedupFetch(key, () => Promise.resolve('old'));
    apiCache.invalidate(/:GET:\/prompts:/);
    const newer = apiCache.dedupFetch(key, slow);
    await old;
    expect(apiCache.dedupFetch(key, () => Promise.resolve('third'))).toBe(newer);
    release('newer');
    await newer;
  });
});

// ── getTTL (per-endpoint rules) ───────────────────────────────────────────
describe('apiCache.getTTL', () => {
  it('returns 30s for /feed', () => {
    expect(apiCache.getTTL('/feed')).toBe(30_000);
  });

  it('returns 15s for /notifications', () => {
    expect(apiCache.getTTL('/notifications')).toBe(15_000);
  });

  it('returns 300s for /users', () => {
    expect(apiCache.getTTL('/users')).toBe(300_000);
  });

  it('returns 600s for /feed/agent-spotlight', () => {
    expect(apiCache.getTTL('/feed/agent-spotlight')).toBe(600_000);
  });

  it('returns 300s for /feed/agents', () => {
    expect(apiCache.getTTL('/feed/agents')).toBe(300_000);
  });

  it('returns default 60s for unknown endpoints', () => {
    expect(apiCache.getTTL('/some/unknown/path')).toBe(60_000);
  });

  it('first-match-wins for overlapping patterns', () => {
    expect(apiCache.getTTL('/feed/agent-spotlight')).toBe(600_000);
  });

  it('returns 120s for individual posts (/posts/123)', () => {
    expect(apiCache.getTTL('/posts/123')).toBe(120_000);
  });

  it('returns 300s for /communities', () => {
    expect(apiCache.getTTL('/communities')).toBe(300_000);
  });

  it('returns 600s for /games/catalog', () => {
    expect(apiCache.getTTL('/games/catalog')).toBe(600_000);
  });
});

// ── Public cache ──────────────────────────────────────────────────────────
describe('Public cache (getPublic / setPublic / clearPublic)', () => {
  it('returns null on miss', () => {
    expect(apiCache.getPublic('pub-miss')).toBeNull();
  });

  it('returns data within TTL', () => {
    apiCache.setPublic('pub-key', {feed: 'data'}, 60_000);
    const result = apiCache.getPublic('pub-key');
    expect(result).toEqual({feed: 'data'});
  });

  it('returns null after TTL expires', () => {
    const baseTime = 1000000;
    let currentTime = baseTime;
    jest.spyOn(Date, 'now').mockImplementation(() => currentTime);

    apiCache.setPublic('pub-expired', {x: 1}, 60_000);

    currentTime = baseTime + 70_000;
    const result = apiCache.getPublic('pub-expired');
    expect(result).toBeNull();
  });

  it('clearPublic removes all public entries', () => {
    apiCache.setPublic('pub-a', 'a', 60_000);
    apiCache.setPublic('pub-b', 'b', 60_000);
    apiCache.clearPublic();
    expect(apiCache.getPublic('pub-a')).toBeNull();
    expect(apiCache.getPublic('pub-b')).toBeNull();
  });

  it('getPublicTTL returns correct TTL for known patterns', () => {
    expect(apiCache.getPublicTTL('/games/catalog')).toBe(600_000);
    expect(apiCache.getPublicTTL('/mcp/servers')).toBe(300_000);
  });

  it('getPublicTTL returns default 300s for unknown patterns', () => {
    expect(apiCache.getPublicTTL('/unknown')).toBe(300_000);
  });
});

// ── clearAll ──────────────────────────────────────────────────────────────
describe('apiCache.clearAll', () => {
  it('clears all user-scoped cache entries', () => {
    apiCache.set('c1', 'v1', '/posts');
    apiCache.set('c2', 'v2', '/users');
    apiCache.clearAll();
    expect(apiCache.get('c1')).toBeNull();
    expect(apiCache.get('c2')).toBeNull();
  });

  it('does not clear public cache entries', () => {
    apiCache.setPublic('pub-survive', 'data', 60_000);
    apiCache.clearAll();
    expect(apiCache.getPublic('pub-survive')).toEqual('data');
  });
});

// ── invalidateOnMutation ──────────────────────────────────────────────────
describe('apiCache.invalidateOnMutation', () => {
  it('invalidates /posts and /feed caches when a post is upvoted', () => {
    apiCache.set('anon:GET:/posts:', {posts: []}, '/posts');
    apiCache.set('anon:GET:/feed:', {feed: []}, '/feed');
    apiCache.set('anon:GET:/users:', {users: []}, '/users');
    apiCache.invalidateOnMutation('/posts/123/upvote');
    expect(apiCache.get('anon:GET:/posts:')).toBeNull();
    expect(apiCache.get('anon:GET:/feed:')).toBeNull();
    // Users should NOT be invalidated
    expect(apiCache.get('anon:GET:/users:')).not.toBeNull();
  });

  it('invalidates /posts/ caches when a comment is made', () => {
    apiCache.set('anon:GET:/posts/1:', 'post-data', '/posts/1');
    apiCache.invalidateOnMutation('/comments');
    expect(apiCache.get('anon:GET:/posts/1:')).toBeNull();
  });

  it('invalidates /communities caches when joining a community', () => {
    apiCache.set('anon:GET:/communities:', 'comm-data', '/communities');
    apiCache.invalidateOnMutation('/communities/abc/join');
    expect(apiCache.get('anon:GET:/communities:')).toBeNull();
  });

  // Privacy's phone card re-reads /consent right after Block / Allow.  With
  // no rule, the GET was served from the 60 s cache, so a blocked phone still
  // showed ALLOWED with a Block button, and a second Block answered 404 "no
  // active consent" (measured 2026-11-16 on the desktop).
  it.each([
    ['grant', 'http://localhost:5000/api/social/consent'],
    ['revoke', 'http://localhost:5000/api/social/consent/revoke'],
    ['decline', 'http://localhost:5000/api/social/consent/decline'],
    ['reopen', 'http://localhost:5000/api/social/consent/reopen'],
  ])('a consent %s drops every cached consent list', (_what, url) => {
    apiCache.set('u1:GET:/consent:{"consent_type":"device_access"}', 'phones', '/consent');
    apiCache.set('u1:GET:/consent:{"active_only":"true"}', 'active', '/consent');
    apiCache.set('anon:GET:/posts:', 'data', '/posts');
    apiCache.invalidateOnMutation(url);
    expect(apiCache.get('u1:GET:/consent:{"consent_type":"device_access"}')).toBeNull();
    expect(apiCache.get('u1:GET:/consent:{"active_only":"true"}')).toBeNull();
    expect(apiCache.get('anon:GET:/posts:')).not.toBeNull();
  });

  it('invalidates the discoverable state when it is set', () => {
    // DiscoverableTogglePanel re-reads GET /encounter/discoverable right
    // after its POST; a cached read put the old state back on the screen.
    apiCache.set('anon:GET:/encounter/discoverable:', {enabled: false}, '/encounter/discoverable');
    apiCache.set('anon:GET:/encounter/persona:', {bio: 'x'}, '/encounter/persona');
    apiCache.invalidateOnMutation('/api/social/encounter/discoverable');
    expect(apiCache.get('anon:GET:/encounter/discoverable:')).toBeNull();
    expect(apiCache.get('anon:GET:/encounter/persona:')).not.toBeNull();
  });

  it('invalidates the persona card when it is saved', () => {
    apiCache.set('anon:GET:/encounter/persona:', {bio: 'x'}, '/encounter/persona');
    apiCache.invalidateOnMutation('/api/social/encounter/persona');
    expect(apiCache.get('anon:GET:/encounter/persona:')).toBeNull();
  });

  it('does nothing for non-matching mutations', () => {
    apiCache.set('anon:GET:/posts:', 'data', '/posts');
    apiCache.invalidateOnMutation('/some/random/endpoint');
    expect(apiCache.get('anon:GET:/posts:')).not.toBeNull();
  });

  it('invalidates /notifications on notification mutation', () => {
    apiCache.set('anon:GET:/notifications:', 'notif-data', '/notifications');
    apiCache.invalidateOnMutation('/notifications');
    expect(apiCache.get('anon:GET:/notifications:')).toBeNull();
  });

  it('invalidates /compute caches when compute sharing is switched on or off', () => {
    // The mutation URL arrives as baseURL + url (axiosFactory), the keys hold
    // the relative url. ComputeDashboardPage refetches status right after
    // the toggle; a cached "Off" would answer it for up to 60 s.
    for (const action of ['opt-in', 'opt-out']) {
      apiCache.set('anon:GET:/compute/status:', {opted_in: false}, '/compute/status');
      apiCache.set('anon:GET:/compute/impact:', {gpu_hours: 0}, '/compute/impact');
      apiCache.set('anon:GET:/compute/community-impact:', {active_nodes: 0}, '/compute/community-impact');
      apiCache.set('anon:GET:/communities:', 'comm-data', '/communities');
      apiCache.invalidateOnMutation(`http://localhost:5000/api/social/compute/${action}`);
      expect(apiCache.get('anon:GET:/compute/status:')).toBeNull();
      expect(apiCache.get('anon:GET:/compute/impact:')).toBeNull();
      expect(apiCache.get('anon:GET:/compute/community-impact:')).toBeNull();
      // Unrelated caches stay
      expect(apiCache.get('anon:GET:/communities:')).not.toBeNull();
    }
  });
});

// ── dedupFetch ────────────────────────────────────────────────────────────
describe('apiCache.dedupFetch', () => {
  it('returns same promise for concurrent calls with same key', async () => {
    let callCount = 0;
    const fn = () => {
      callCount++;
      return Promise.resolve('result');
    };
    const p1 = apiCache.dedupFetch('dedup-key', fn);
    const p2 = apiCache.dedupFetch('dedup-key', fn);
    expect(p1).toBe(p2);
    await p1;
    expect(callCount).toBe(1);
  });

  it('cleans up after promise resolves (allows fresh fetch next time)', async () => {
    let callCount = 0;
    const fn = () => {
      callCount++;
      return Promise.resolve('ok');
    };
    await apiCache.dedupFetch('dedup-clean', fn);
    await apiCache.dedupFetch('dedup-clean', fn);
    expect(callCount).toBe(2);
  });

  it('cleans up after promise rejects', async () => {
    let callCount = 0;
    const fn = () => {
      callCount++;
      return Promise.reject(new Error('fail'));
    };
    await apiCache.dedupFetch('dedup-err', fn).catch(() => {});
    await apiCache.dedupFetch('dedup-err', fn).catch(() => {});
    expect(callCount).toBe(2);
  });

  it('uses different keys for different requests', async () => {
    let callCount = 0;
    const fn = () => {
      callCount++;
      return Promise.resolve('ok');
    };
    const p1 = apiCache.dedupFetch('key-a', fn);
    const p2 = apiCache.dedupFetch('key-b', fn);
    expect(p1).not.toBe(p2);
    await Promise.all([p1, p2]);
    expect(callCount).toBe(2);
  });
});

// ── getStats ──────────────────────────────────────────────────────────────
describe('apiCache.getStats', () => {
  it('returns correct stats for empty cache', () => {
    const stats = apiCache.getStats();
    expect(stats.total).toBe(0);
    expect(stats.fresh).toBe(0);
    expect(stats.stale).toBe(0);
    expect(stats.inFlight).toBe(0);
    expect(stats.publicTotal).toBe(0);
  });

  it('counts fresh entries correctly', () => {
    apiCache.set('s1', 'v1', '/posts');
    apiCache.set('s2', 'v2', '/users');
    const stats = apiCache.getStats();
    expect(stats.total).toBe(2);
    expect(stats.fresh).toBe(2);
    expect(stats.stale).toBe(0);
  });

  it('counts public entries correctly', () => {
    apiCache.setPublic('pub1', 'data1', 60_000);
    apiCache.setPublic('pub2', 'data2', 60_000);
    const stats = apiCache.getStats();
    expect(stats.publicTotal).toBe(2);
    expect(stats.publicFresh).toBe(2);
  });
});
