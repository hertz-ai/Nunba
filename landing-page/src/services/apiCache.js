/**
 * apiCache.js — Smart API cache with request deduplication and stale-while-revalidate.
 *
 * Provides automatic caching at the axios interceptor level so every API consumer
 * benefits without per-component work.
 *
 * Patterns extracted from:
 * - GameAssetService.js _inFlight Map (request dedup)
 * - MediaCacheManager.js TTL + LRU (cache eviction)
 */

// ── TTL Configuration (ms) ──────────────────────────────────────────────
const DEFAULT_TTL = 60_000; // 1 minute

// Refresh ahead, TTL only evicts (owner 2026-12-13: "proiactively refreshing stale
// agents before TTL by design so that TTL is only for eviction ... tie them
// togather").  An entry is served with no request until this fraction of its
// TTL; from there to its TTL it is still served and a read renews it in the
// background (axiosFactory), so a copy in use is replaced before it expires.
// Past its TTL it is gone and the next read waits for the server.
const REFRESH_AHEAD = 0.75;

const TTL_RULES = [
  // ── Specific patterns FIRST (first-match-wins) ──
  {pattern: /\/feed\/agent-spotlight/, ttl: 600_000}, // 10min — spotlight is curated
  {pattern: /\/feed\/agents/, ttl: 300_000}, // 5min  — agent feed
  {pattern: /\/feed/, ttl: 30_000}, // 30s   — main feed changes often
  {pattern: /\/notifications/, ttl: 15_000}, // 15s   — time-sensitive
  {pattern: /\/posts\/[^/]+$/, ttl: 120_000}, // 2min  — individual posts
  {pattern: /\/posts/, ttl: 60_000}, // 1min  — post lists
  {pattern: /\/users/, ttl: 300_000}, // 5min  — user profiles
  {pattern: /\/communities/, ttl: 300_000}, // 5min  — communities
  {pattern: /\/games\/catalog/, ttl: 600_000}, // 10min — game catalog
  {pattern: /\/games/, ttl: 300_000}, // 5min  — game data
  {pattern: /\/marketplace\/categories/, ttl: 600_000}, // 10min — static categories
  {pattern: /\/marketplace\/listings\/[^/]+$/, ttl: 120_000}, // 2min — single listing
  {pattern: /\/marketplace/, ttl: 120_000}, // 2min  — marketplace data
  {pattern: /\/mcp/, ttl: 300_000}, // 5min  — MCP tool registry
  {pattern: /\/search/, ttl: 60_000}, // 1min  — search results
  {pattern: /\/auth\/me/, ttl: 300_000}, // 5min  — current user
  {pattern: /\/resonance/, ttl: 120_000}, // 2min  — resonance data
  {pattern: /\/achievements/, ttl: 300_000}, // 5min  — achievements
  // The agent list and an agent's chat history, read on every agent switch (2-6
  // times each per switch, measured 13 Dec).  A re-read that must see a new
  // agent (#230) or a new turn drops its entry first (invalidate).
  {pattern: /\/prompts/, ttl: 60_000}, // 1min  — agent list
  {pattern: /\/conversation/, ttl: 60_000}, // 1min  — an agent's chat rows
];

// ── Mutation → Invalidation Rules ───────────────────────────────────────
// When a mutation (POST/PUT/PATCH/DELETE) hits a pattern, invalidate matching GET caches.
const INVALIDATION_RULES = [
  {mutation: /\/posts\/[^/]+\/upvote/, invalidate: [/\/posts/, /\/feed/]},
  {mutation: /\/posts\/[^/]+\/downvote/, invalidate: [/\/posts/, /\/feed/]},
  {mutation: /\/posts$/, invalidate: [/\/posts/, /\/feed/]},
  {mutation: /\/posts\/[^/]+$/, invalidate: [/\/posts/, /\/feed/]},
  {mutation: /\/comments/, invalidate: [/\/posts\//]},
  {mutation: /\/communities\/[^/]+\/join/, invalidate: [/\/communities/]},
  {mutation: /\/communities\/[^/]+\/leave/, invalidate: [/\/communities/]},
  {mutation: /\/compute\/opt-(in|out)/, invalidate: [/\/compute\//]},
  {mutation: /\/users\/[^/]+\/follow/, invalidate: [/\/users/]},
  {mutation: /\/notifications/, invalidate: [/\/notifications/]},
  {mutation: /\/auth\//, invalidate: [/\/auth\/me/]},
  // Grant / revoke / decline / reopen change what GET /consent lists; the
  // Privacy cards re-read it right after the change (a blocked phone kept
  // showing ALLOWED from the cache).
  {mutation: /\/consent(\/(revoke|decline|reopen))?$/, invalidate: [/\/consent/]},
  // DiscoverableTogglePanel re-reads its state right after a toggle; a cached
  // read put the old state (e.g. "off" after turning it on) back on screen.
  {mutation: /\/encounter\/discoverable/, invalidate: [/\/encounter\/discoverable/]},
  {mutation: /\/encounter\/persona/, invalidate: [/\/encounter\/persona/]},
];

// ── Public Cache TTL Rules ────────────────────────────────────────────
// Public content is cached longer and shared across all users (survives logout).
const PUBLIC_TTL_RULES = [
  {pattern: /\/feed\/agent-spotlight/, ttl: 600_000}, // 10min — spotlight curated
  {pattern: /\/feed\/agents/, ttl: 600_000}, // 10min — agent feed
  {pattern: /\/games\/catalog/, ttl: 600_000}, // 10min — game catalog
  {pattern: /\/mcp\/servers/, ttl: 300_000}, // 5min  — MCP servers
  {pattern: /\/mcp\/discover/, ttl: 300_000}, // 5min  — MCP discover
  {pattern: /\/marketplace\/categories/, ttl: 600_000}, // 10min — static categories
  {pattern: /\/marketplace\/listings/, ttl: 300_000}, // 5min  — public listings
];

const PUBLIC_DEFAULT_TTL = 300_000; // 5min default for public content

// ── Cache Store ─────────────────────────────────────────────────────────
const _cache = new Map(); // key → { data, timestamp, ttl } (user-scoped)
const _publicCache = new Map(); // key → { value, expiresAt }    (shared, no user scope)
const _inFlight = new Map(); // key → Promise (dedup concurrent identical requests)

const MAX_ENTRIES = 500;
const MAX_PUBLIC_ENTRIES = 200;

/**
 * Get current user identifier for cache isolation.
 * Uses a lightweight hash of the access token to avoid cross-user cache bleed.
 */
function _getUserScope() {
  try {
    const token = localStorage.getItem('access_token');
    if (!token) return 'anon';
    // Use first 8 chars of JWT payload hash as user scope (fast, no PII)
    // A Hevolve login is opaque (no dots): hash the whole token, or every
    // cloud account shares one scope and is served the last one's data (#254).
    const payload = token.split('.')[1] || token;
    let hash = 0;
    for (let i = 0; i < payload.length; i++) {
      hash = ((hash << 5) - hash + payload.charCodeAt(i)) | 0;
    }
    return hash.toString(36);
  } catch {
    return 'anon';
  }
}

/**
 * Build a deterministic cache key from request config.
 * Pattern: userScope:METHOD:url:paramHash
 * User scope ensures one user's cached data never bleeds into another session.
 * When config._publicScope is true, uses 'pub' prefix instead of user scope.
 */
function buildKey(config) {
  const scope = config._publicScope ? 'pub' : _getUserScope();
  const method = (config.method || 'get').toUpperCase();
  const url = config.url || '';
  const params = config.params
    ? JSON.stringify(config.params, Object.keys(config.params).sort())
    : '';
  return `${scope}:${method}:${url}:${params}`;
}

/**
 * Get TTL for a given URL path.
 */
function getTTL(url) {
  for (const rule of TTL_RULES) {
    if (rule.pattern.test(url)) return rule.ttl;
  }
  return DEFAULT_TTL;
}

/**
 * Get public TTL for a given URL path.
 */
function getPublicTTL(url) {
  for (const rule of PUBLIC_TTL_RULES) {
    if (rule.pattern.test(url)) return rule.ttl;
  }
  return PUBLIC_DEFAULT_TTL;
}

/**
 * Check if a cache entry is still fresh: served with no request, until its
 * refresh point (REFRESH_AHEAD of its TTL).
 */
function isFresh(entry) {
  return Date.now() - entry.timestamp < entry.ttl * REFRESH_AHEAD;
}

/**
 * Check if a cache entry is past its refresh point but still served while it
 * is renewed in the background.  Its TTL is where it is evicted (was 2x TTL).
 */
function isUsable(entry) {
  return Date.now() - entry.timestamp < entry.ttl;
}

/**
 * Store a response in cache.
 */
function set(key, data, url) {
  // LRU eviction: remove oldest entries when exceeding max
  if (_cache.size >= MAX_ENTRIES) {
    let oldest = null;
    let oldestTime = Infinity;
    for (const [k, v] of _cache) {
      if (v.timestamp < oldestTime) {
        oldestTime = v.timestamp;
        oldest = k;
      }
    }
    if (oldest) _cache.delete(oldest);
  }

  _cache.set(key, {
    data,
    timestamp: Date.now(),
    ttl: getTTL(url),
  });
}

/**
 * Get a cached response.
 * Returns { data, stale } or null.  stale: past the refresh point, so the
 * caller serves data AND renews the entry; null past the TTL (evicted).
 */
function get(key) {
  const entry = _cache.get(key);
  if (!entry) return null;

  if (isFresh(entry)) {
    return {data: entry.data, stale: false};
  }

  if (isUsable(entry)) {
    return {data: entry.data, stale: true};
  }

  // Too old — evict
  _cache.delete(key);
  return null;
}

// ── Public Cache Operations ───────────────────────────────────────────

/**
 * Store a response in the public cache WITHOUT user scope prefix.
 * Public cache entries use { value, expiresAt } structure.
 * @param {string} key — cache key (should be built with _publicScope: true)
 * @param {*} data — response data to cache
 * @param {number} ttl — time-to-live in milliseconds
 */
function setPublic(key, data, ttl) {
  // LRU eviction for public cache
  if (_publicCache.size >= MAX_PUBLIC_ENTRIES) {
    let oldest = null;
    let oldestExpiry = Infinity;
    for (const [k, v] of _publicCache) {
      if (v.expiresAt < oldestExpiry) {
        oldestExpiry = v.expiresAt;
        oldest = k;
      }
    }
    if (oldest) _publicCache.delete(oldest);
  }

  _publicCache.set(key, {
    value: data,
    expiresAt: Date.now() + ttl,
  });
}

/**
 * Get a cached response from the public cache.
 * Returns the cached data if not expired, null otherwise.
 */
function getPublic(key) {
  const entry = _publicCache.get(key);
  if (!entry) return null;

  if (Date.now() < entry.expiresAt) {
    return entry.value;
  }

  // Expired — evict
  _publicCache.delete(key);
  return null;
}

/**
 * Clear all public cache entries explicitly.
 */
function clearPublic() {
  _publicCache.clear();
}

/**
 * Invalidate cache entries matching URL patterns after a mutation.
 */
function invalidateOnMutation(url) {
  for (const rule of INVALIDATION_RULES) {
    if (rule.mutation.test(url)) {
      for (const [key] of _cache) {
        for (const pattern of rule.invalidate) {
          if (pattern.test(key)) {
            _cache.delete(key);
            break;
          }
        }
      }
    }
  }
}

/**
 * Drop the user-scoped entries, and the reads in flight, whose key matches
 * `pattern`, so the next read asks the server.  For a read that must see a
 * change no mutation of a caching client announced: an agent built by a chat
 * turn (#230), a turn the page just saved.  A dropped read in flight is never
 * joined again, and its answer is not stored when it lands (the factory stores
 * only for a read that still owns its slot, dedupFetch's owns()): it may hold what the
 * server had before the change.
 */
function invalidate(pattern) {
  for (const key of [..._cache.keys()]) {
    if (pattern.test(key)) _cache.delete(key);
  }
  for (const key of [..._inFlight.keys()]) {
    if (pattern.test(key)) _inFlight.delete(key);
  }
}

/**
 * Deduplicate concurrent identical GET requests.
 * If a request for `key` is already in-flight, return the existing promise.
 * `fn` gets `owns()`, true while this read still holds its slot: not dropped
 * by invalidate, not replaced by a newer read of the key.  A function, not an
 * object: axios copies plain-object options before the promise exists, so a
 * slot object reached the response with promise null and nothing was ever
 * stored (rv_278 N1); a function passes through as it is.
 */
function dedupFetch(key, fn) {
  if (_inFlight.has(key)) {
    return _inFlight.get(key);
  }
  let promise = null;
  const owns = () => promise !== null && _inFlight.get(key) === promise;
  promise = fn(owns).finally(() => {
    // Only its own slot: invalidate may have dropped it and a newer read taken the key.
    if (_inFlight.get(key) === promise) _inFlight.delete(key);
  });
  _inFlight.set(key, promise);
  return promise;
}

/**
 * Clear all user-scoped cache entries. Call on logout.
 * Public cache is intentionally preserved — public content survives logout.
 */
function clearAll() {
  _cache.clear();
  _inFlight.clear();
}

/**
 * Get cache stats for debugging.
 */
function getStats() {
  let fresh = 0;
  let stale = 0;
  for (const [, entry] of _cache) {
    if (isFresh(entry)) fresh++;
    else stale++;
  }
  let publicFresh = 0;
  let publicExpired = 0;
  const now = Date.now();
  for (const [, entry] of _publicCache) {
    if (now < entry.expiresAt) publicFresh++;
    else publicExpired++;
  }
  return {
    total: _cache.size,
    fresh,
    stale,
    inFlight: _inFlight.size,
    publicTotal: _publicCache.size,
    publicFresh,
    publicExpired,
  };
}

// Clear cache on auth expiry
if (typeof window !== 'undefined') {
  window.addEventListener('auth:expired', clearAll);
}

export const apiCache = {
  buildKey,
  get,
  set,
  getPublic,
  setPublic,
  clearPublic,
  getPublicTTL,
  invalidateOnMutation,
  invalidate,
  dedupFetch,
  clearAll,
  getStats,
  getTTL,
};
