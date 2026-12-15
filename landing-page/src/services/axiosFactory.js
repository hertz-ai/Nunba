/**
 * axiosFactory.js — Single factory for authenticated axios instances.
 * All API services should use createApiClient() instead of duplicating interceptors.
 *
 * Built-in smart caching:
 * - GET requests are cached with per-endpoint TTL
 * - Concurrent identical GETs are deduplicated (one HTTP round-trip)
 * - Stale-while-revalidate: cached data returned instantly, revalidated in background
 * - Mutations (POST/PUT/PATCH/DELETE) auto-invalidate related GET caches
 * - Opt out with { cache: false } in request config
 */

import {apiCache} from './apiCache';

import axios from 'axios';

// Lazy-imported to avoid circular: axiosFactory ← socialApi ←
// SocialContext ← useAuthSession ← (would-be-loop).  Phase 5 of auth
// consolidation: 401 interceptor routes through the canonical
// clearAccessTokenForExpiry() writer which preserves recovery keys
// and fires the legacy 'auth:expired' event for SocialContext's
// silent-recovery listener.
let _clearAccessTokenForExpiry = null;
function _getClearTokenWriter() {
  if (_clearAccessTokenForExpiry) return _clearAccessTokenForExpiry;
  try {
    _clearAccessTokenForExpiry =
      require('../hooks/useAuthSession').clearAccessTokenForExpiry;
  } catch (_e) {
    // Fallback to inline (test env where the hook hasn't loaded).
    _clearAccessTokenForExpiry = () => {
      localStorage.removeItem('access_token');
      try { window.dispatchEvent(new Event('auth:expired')); } catch (_e2) {}
    };
  }
  return _clearAccessTokenForExpiry;
}

// The path the error banner is told about (and keys its dedup on).
function _pathOf(config) {
  return (config?.baseURL || '') + (config?.url || '');
}

// #112 (owner: the floating window repeated "Network glitch"): paths whose
// last request got no answer at all (status 0: a timeout, no connection) and
// have not answered since.  The banner's 5 s dedup cannot span a 30 s poll
// (SocialContext's unread poll), so every tick of one outage said it again.
// A path says it once per outage; any answer on it, an HTTP error too, ends
// the outage.  One set for every client on this page.
const _unansweredPaths = new Set();

export function createApiClient(
  baseURL,
  {timeout = 15000, handle401 = true, cache = true} = {}
) {
  const instance = axios.create({
    baseURL,
    headers: {'Content-Type': 'application/json'},
    timeout,
  });

  // ── Auth interceptor ────────────────────────────────────────────────
  // The person's bearer token goes on every request, with one way to keep
  // it off:
  //   sendToken: false on one REQUEST of a client that otherwise sends it.
  //     The checkout's /makepayment asks for no token (the account store
  //     wants it only on /addsubscription_by_phone).
  instance.interceptors.request.use((config) => {
    const token = localStorage.getItem('access_token');
    if (token && config.sendToken !== false) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  });

  if (cache) {
    // ── Cache request interceptor ───────────────────────────────────
    // For GET requests: check public cache FIRST, then user-scoped cache.
    // Return cached data if fresh, skip network entirely.
    // If stale: return cached data immediately AND trigger background revalidation.
    instance.interceptors.request.use((config) => {
      const method = (config.method || 'get').toLowerCase();
      if (method !== 'get' || config.cache === false) return config;

      // The background refresh started below: to the server, and its answer
      // renews the entry (the response interceptor stores it under this key).
      if (config._refresh) {
        config._cacheKey = apiCache.buildKey(config);
        return config;
      }

      // ── Check public cache first ──────────────────────────────────
      const publicKey = apiCache.buildKey({...config, _publicScope: true});
      const publicCached = apiCache.getPublic(publicKey);
      if (publicCached !== null) {
        // Fresh public cache hit — serve to everyone without re-fetching
        config._fromCache = true;
        config.adapter = () =>
          Promise.resolve({
            data: publicCached,
            status: 200,
            statusText: 'OK (public cache)',
            headers: {},
            config,
          });
        return config;
      }

      // ── Check user-scoped cache ───────────────────────────────────
      const key = apiCache.buildKey(config);
      const cached = apiCache.get(key);

      if (cached && !cached.stale) {
        // Fresh cache hit — skip network entirely
        config._fromCache = true;
        config.adapter = () =>
          Promise.resolve({
            data: cached.data,
            status: 200,
            statusText: 'OK (cache)',
            headers: {},
            config,
          });
        return config;
      }

      if (cached && cached.stale) {
        // Past its refresh point, short of its TTL: served now, renewed in the
        // background (owner 2026-12-13: "new data is persisted before TTL
        // expiry").  Until then this branch waited for the server and kept the
        // copy only for a failure.  One refresh per entry however many read
        // it; a failed one leaves the copy to its TTL, with no banner.
        apiCache
          .dedupFetch(`refresh:${key}`, (owns) =>
            instance.request({
              method: 'get',
              url: config.url,
              params: config.params,
              headers: config.headers,
              timeout: config.timeout,
              sendToken: config.sendToken,
              silentError: true,
              _refresh: true,
              _owns: owns,
            })
          )
          .catch(() => {});
        config._fromCache = true;
        config.adapter = () =>
          Promise.resolve({
            data: cached.data,
            status: 200,
            statusText: 'OK (cache, refreshing)',
            headers: {},
            config,
          });
        return config;
      }

      // Tag config for dedup + caching in response interceptor
      config._cacheKey = config._cacheKey || key;
      return config;
    });
  }

  // ── Response interceptor ──────────────────────────────────────────
  instance.interceptors.response.use(
    (response) => {
      const data = response.data;
      // An answer on this path ends its no-answer outage (#112).
      _unansweredPaths.delete(_pathOf(response.config));

      if (cache) {
        const config = response.config || {};
        const method = (config.method || 'get').toLowerCase();

        // An answer the cache gave is not stored again: stored, it restarted the entry's clock
        // on every read, so a list read often never reached its refresh point (13 Dec).  Nor is
        // the answer of a read that invalidate dropped while it was out (dedupFetch's owns()): it
        // may be what the server held before the change (rv_278 M2).
        if (method === 'get' && config.cache !== false && !config._fromCache
            && (!config._owns || config._owns())) {
          // Cache the GET response in user-scoped cache
          const key = config._cacheKey || apiCache.buildKey(config);
          const url = (config.baseURL || '') + (config.url || '');
          apiCache.set(key, data, url);

          // Also store in public cache if response signals public scope
          const isPublicHeader =
            response.headers?.['x-cache-scope'] === 'public';
          const isPublicData = data?._public === true;
          if (isPublicHeader || isPublicData) {
            const publicKey = apiCache.buildKey({
              ...config,
              _publicScope: true,
            });
            const publicTTL = apiCache.getPublicTTL(url);
            apiCache.setPublic(publicKey, data, publicTTL);
          }
        } else if (['post', 'put', 'patch', 'delete'].includes(method)) {
          // Mutation — invalidate related caches
          const url = (config.baseURL || '') + (config.url || '');
          apiCache.invalidateOnMutation(url);
        }
      }

      return data;
    },
    (error) => {
      if (handle401 && error.response?.status === 401) {
        // Phase 5 — canonical 401 invalidation.  Same observable
        // behavior as the prior 2 lines (remove access_token +
        // dispatch auth:expired); SocialContext silent-recovery
        // listener still fires.
        //
        // Only a 401 for the token the page holds NOW says that token is
        // dead.  A request that went out with no token, or an older one (the
        // startup burst before useStorageSync restores the sign-in), must
        // not erase the token restored since (live 2026-11-25).  With no
        // token on the page there is nothing to erase: as before.
        const current = localStorage.getItem('access_token');
        const headers = error.config?.headers;
        const sent = headers && typeof headers.get === 'function'
          ? headers.get('Authorization')
          : headers?.Authorization;
        if (!current || sent === `Bearer ${current}`) {
          _getClearTokenWriter()();
        }
      }

      // Surface server-side faults to the global ApiErrorBanner so the
      // user sees a toast instead of a silent empty surface — same
      // visibility contract as Hevolve RN's ApiErrorBanner + iOS Swift
      // mirror.  Mirrors the (path, status, method) shape both clients
      // emit so cross-platform diagnostic discipline stays uniform.
      //
      // silentError (per request): true keeps every failure of the request
      // off the banner; a list of statuses (compared as numbers) keeps only
      // those off, for a caller that handles them itself and still wants the
      // rest said.  The page's mount-time background reads of HARTOS social
      // routes pass [404]: they run while HARTOS may still be registering
      // the routes (measured 2026-11-07: /auth/me asked at 11:26:13.564,
      // social_bp registered at 11:26:14.18) and each handles that 404.
      try {
        if (typeof window !== 'undefined' && error?.config) {
          const status = Number(error.response?.status) || 0;
          const silent = error.config.silentError;
          const silenced = Array.isArray(silent)
            ? silent.some((s) => Number(s) === status)
            : Boolean(silent);
          const url = _pathOf(error.config);
          // #112: no answer (status 0) is said once per outage of its path;
          // an HTTP error is an answer, so it ends that outage.
          let saidThisOutage = false;
          if (status !== 0) {
            _unansweredPaths.delete(url);
          } else if (!silenced) {
            saidThisOutage = _unansweredPaths.has(url);
            _unansweredPaths.add(url);
          }
          if (!silenced && !saidThisOutage) {
            const method = String(error.config.method || 'get').toUpperCase();
            window.dispatchEvent(new CustomEvent('hevolve:api-error', {
              detail: {status, path: url, method},
            }));
          }
        }
      } catch (_) { /* never let a banner emit break the API call */ }

      // No stale copy answers a failed read any more (it did, up to 2x TTL): a copy is served
      // to its TTL whatever the network does, and past it is gone (owner 2026-12-13: "TTL is
      // only for eviction of old stale data").

      // keepStatus (opt-in per request): the rejection keeps the HTTP
      // status beside the server's JSON, and says it even when the body is
      // not JSON (an HTML 500 page, an empty 401), where the plain data
      // rejection below carries nothing at all.  constants/steerOutcome
      // words "server error (500)" / "Sign in" from it.
      if (error.config?.keepStatus && error.response) {
        const {status, data: body} = error.response;
        return Promise.reject(body && typeof body === 'object' && !Array.isArray(body)
          ? {...body, status}
          : {status});
      }

      return Promise.reject(error.response ? error.response.data : error);
    }
  );

  // ── Wrap request method to add dedup for GETs ─────────────────────
  if (cache) {
    const originalRequest = instance.request.bind(instance);
    instance.request = function (config) {
      const method = (config.method || 'get').toLowerCase();
      // A background refresh never joins the read that started it (same key),
      // whose answer is the cached copy.
      if (method === 'get' && config.cache !== false && !config._refresh) {
        const key = apiCache.buildKey(config);
        return apiCache.dedupFetch(key, (owns) => originalRequest({...config, _owns: owns}));
      }
      return originalRequest(config);
    };

    // Wrap convenience methods that use request() internally
    const originalGet = instance.get.bind(instance);
    instance.get = function (url, config = {}) {
      const fullConfig = {...config, url, method: 'get'};
      const key = apiCache.buildKey(fullConfig);
      return apiCache.dedupFetch(key, (owns) => originalGet(url, {...config, _owns: owns}));
    };
  }

  return instance;
}
