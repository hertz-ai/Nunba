/**
 * useAuthSession.js — READ-ONLY auth/session view (Phase 1 of consolidation).
 *
 * This hook is the first step of an incremental migration from the
 * 14-site fragmented identity model to a single source of truth.  It
 * INTENTIONALLY does NOT replace any writers yet — every existing
 * localStorage.setItem / removeItem / decrypt call elsewhere in the
 * tree continues to function unchanged.  This hook only OBSERVES.
 *
 * Consumers should swap their inline `localStorage.getItem('user_id')
 * → decrypt(...)` patterns for `useAuthSession()` one at a time
 * (Phase 2 migrations), verifying behavior with cypress on each.
 *
 * Reactive surface — re-renders on:
 *   • mount (initial read)
 *   • 'storage' (cross-tab setItem from another window/tab)
 *   • 'nunba:storage_hydrated' (useStorageSync's hydrate-complete signal)
 *   • 'nunba:auth_changed' (OtpAuthModal post-signin signal)
 *   • document 'visibilitychange' returning visible
 *   • 1s same-tab poll fallback (SocialContext.guestRecover and other
 *     same-tab setItem callers don't fire the 'storage' event)
 *
 * Shape — stable contract that downstream readers can rely on:
 *   {
 *     status: 'cloud' | 'guest' | 'pending' | 'unauthenticated',
 *     identity: {
 *       user_id:      string | null,  // decrypted cloud OR raw guest
 *       email:        string | null,  // decrypted cloud OR null
 *       display_name: string | null,  // hart_name OR guest_name OR null
 *       agentname:    string | null,  // AI brand (e.g. "Hevolve")
 *       hart_node:    string | null,  // local HART name (e.g. "Radiant.Green.lawliet")
 *     },
 *     tokens: {
 *       cloud:        string | null,  // Kong-issued bearer
 *       refresh:      string | null,  // for /refresh_tokens
 *       expire_at:    number | null,  // ms-epoch, null if unknown
 *     },
 *     hart: {
 *       sealed:   boolean,
 *       name:     string | null,
 *       emoji:    string | null,
 *       language: string | null,
 *     },
 *     pending_cloud: {                 // useStorageSync sentinel — user_data.json
 *       user_id: string | null,        // had user_id+email but token=null
 *       email:   string | null,
 *     },
 *     account: {                       // the cloud account whose keys are
 *       email: string | null,          // still here (signed in, or its token
 *       phone: string | null,          // lost), or null when there is none
 *     } | null,
 *     isAuthenticated: boolean,        // derived: status in {'cloud','guest'}
 *   }
 *
 * Status semantics:
 *   'cloud'           — cloud bearer present AND decrypts/identity resolves
 *   'guest'           — guest_mode='true' AND guest_user_id present
 *   'pending'         — useStorageSync wrote pending_cloud_* sentinel
 *                       (user_data.json has user_id+email but no token),
 *                       or a cloud user_id that decrypts is here with no
 *                       token (a 401 or an expired sign-in): the person
 *                       signs in again; the page is never the guest then
 *   'unauthenticated' — nothing usable in localStorage
 *
 * IMPORTANT — READ-ONLY:
 *   This hook does NOT setItem.  It does NOT clear keys.  It does NOT
 *   call /api/storage/set.  The 14-site fragmentation problem is
 *   fixed by migrating CONSUMERS to read here, then in Phase 3
 *   centralizing the writers behind named imperative functions
 *   exported from this module.  Until then, all existing
 *   localStorage.setItem call sites keep working unchanged.
 */
import {decrypt, encrypt} from '../utils/encryption';

import axios from 'axios';
import {useEffect, useState, useCallback} from 'react';


/**
 * Single read pass over localStorage → canonical session shape.
 * Pulled out so jest can call it deterministically without React.
 */
export function readAuthSession() {
  const get = (k) => {
    try {
      return localStorage.getItem(k);
    } catch {
      return null;
    }
  };

  const access_token = get('access_token');
  const refresh_token = get('refresh_token');
  const expire_token_raw = get('expire_token');

  // Cloud encrypted keys (OtpAuthModal writes via CryptoJS.AES).
  const user_id_enc = get('user_id');
  const email_enc = get('email_address');
  let cloud_user_id = null;
  let cloud_email = null;
  try {
    cloud_user_id = user_id_enc ? decrypt(user_id_enc) : null;
  } catch {
    cloud_user_id = null;
  }
  try {
    cloud_email = email_enc ? decrypt(email_enc) : null;
  } catch {
    cloud_email = null;
  }

  // Raw cloud-or-guest id mirrors (Agent.js URL-param keyset).
  const hevolve_access_id = get('hevolve_access_id');
  const guest_user_id = get('guest_user_id');
  const social_user_id = get('social_user_id');

  // Guest mode flags.
  const guest_mode = get('guest_mode') === 'true';
  const guest_name = get('guest_name') || null;
  const guest_name_verified = get('guest_name_verified') === 'true';

  // Brand + node identity.
  const agentname = get('agentname') || null;

  // HART local identity.
  const hart_sealed = get('hart_sealed') === 'true';
  const hart_name = get('hart_name') || null;
  const hart_emoji = get('hart_emoji') || null;
  const hart_language = get('hart_language') || null;

  // Partial-cloud-state sentinel (useStorageSync writes this when
  // user_data.json has user_id+email but no access_token).
  const pending_cloud_user_id = get('pending_cloud_user_id') || null;
  const pending_cloud_email = get('pending_cloud_email') || null;

  // expire_token is currently stored as seconds-duration (OtpAuthModal:316)
  // not absolute ms-epoch — that's a latent bug tracked separately.  We
  // surface null until that's fixed so callers don't false-expire.
  // TODO: when OtpAuthModal switches to absolute epoch, return ms here.
  const expire_at = null;
  void expire_token_raw;

  // Status resolution — deterministic order, first-match wins:
  //   cloud  > pending (cloud user_id, no token) > guest > pending > unauthenticated
  let status = 'unauthenticated';
  let user_id = null;
  let email = null;
  let display_name = null;

  if (access_token && cloud_user_id) {
    status = 'cloud';
    user_id = cloud_user_id;
    email = cloud_email;
    display_name = hart_name || guest_name || cloud_email || null;
  } else if (cloud_user_id) {
    // A cloud account with no token (a 401 removed it, or it expired) is
    // signed out, not a guest.  guest_mode and a guest_user_id are almost
    // always here too (the HART seal and the desktop's hardware guest id
    // set them), and reading that as 'guest' made the page post the guest
    // id, which replaced the account as the desktop's owner (2026-11-24).
    status = 'pending';
    user_id = cloud_user_id;
    email = cloud_email;
    display_name = hart_name || guest_name || cloud_email || null;
  } else if (guest_mode && guest_user_id) {
    status = 'guest';
    user_id = guest_user_id;
    email = null;
    display_name = hart_name || guest_name || null;
  } else if (pending_cloud_user_id) {
    status = 'pending';
    user_id = pending_cloud_user_id;
    email = pending_cloud_email;
    display_name = hart_name || guest_name || pending_cloud_email || null;
  }

  // hart_node is the HART local name — only meaningful in guest/pending.
  // For cloud users it's still set in localStorage but not part of their
  // primary identity (cloud users still have a HART node alongside).
  const hart_node = guest_name || hart_name;

  // Token authority demarcation (Phase 7.1):
  //
  // The localStorage key `access_token` is overloaded — it stores
  // EITHER a Kong-issued cloud bearer (from azurekong.hertzai.com
  // /data/varify_otp) OR a HARTOS-issued guest JWT (from
  // /social/guest_register).  They are NOT interchangeable:
  //   - Kong tokens authenticate against azurekong.* APIs
  //   - HARTOS guest JWTs authenticate against the local Flask /social/*
  //     routes (HARTOS_SECRET-signed)
  //
  // Storage-key migration would be invasive (every existing consumer
  // reads `access_token`), so the session shape does the demarcation:
  // tokens.cloud is null unless status='cloud'; tokens.hartos_local
  // is null unless status='guest'.  Consumers that need to know which
  // authority a token belongs to read from the right field; consumers
  // that just need "the bearer for the current API call" can fall
  // back to `tokens.cloud || tokens.hartos_local`.
  const cloud_token = status === 'cloud' ? (access_token || null) : null;
  const hartos_local_token =
    status === 'guest' ? (access_token || null) : null;

  // The account whose keys are still here, so the login dialog can name
  // it.  A 401 keeps the encrypted email and phone; the pending state has
  // only the email.  An email the sign-in answer did not carry was stored
  // as the text 'undefined' and is not an email.
  const account_email = [cloud_email, pending_cloud_email].find(
    (v) => v && !['undefined', 'null'].includes(v)) || null;
  const account_phone = readSessionPhone();
  const account = (account_email || account_phone)
    ? {email: account_email, phone: account_phone}
    : null;

  return {
    status,
    identity: {
      user_id,
      email,
      display_name,
      agentname,
      hart_node,
    },
    tokens: {
      cloud: cloud_token,
      hartos_local: hartos_local_token,
      refresh: refresh_token || null,
      expire_at,
    },
    hart: {
      sealed: hart_sealed,
      name: hart_name,
      emoji: hart_emoji,
      language: hart_language,
    },
    pending_cloud: {
      user_id: pending_cloud_user_id,
      email: pending_cloud_email,
    },
    account,
    isAuthenticated: status === 'cloud' || status === 'guest',

    // Raw / mirror fields surfaced for consumers that historically
    // keyed off them.  Phase-2 migrations will collapse these into the
    // canonical fields above as each consumer is moved over.
    _raw: {
      guest_user_id,
      social_user_id,
      hevolve_access_id,
      guest_mode,
      guest_name,
      guest_name_verified,
    },
  };
}

// Identity-stable session "equality" — two snapshots are equal when
// every field that callers consume is shallow-equal.  Used by the
// reducer to skip setState calls that would no-op render but burn
// React reconciler cycles.
function _sessionEqual(a, b) {
  if (a === b) return true;
  if (!a || !b) return false;
  return (
    a.status === b.status &&
    a.identity.user_id === b.identity.user_id &&
    a.identity.email === b.identity.email &&
    a.identity.display_name === b.identity.display_name &&
    a.identity.agentname === b.identity.agentname &&
    a.identity.hart_node === b.identity.hart_node &&
    a.tokens.cloud === b.tokens.cloud &&
    a.tokens.refresh === b.tokens.refresh &&
    a.tokens.expire_at === b.tokens.expire_at &&
    a.hart.sealed === b.hart.sealed &&
    a.hart.name === b.hart.name &&
    a.hart.emoji === b.hart.emoji &&
    a.hart.language === b.hart.language &&
    a.pending_cloud.user_id === b.pending_cloud.user_id &&
    a.pending_cloud.email === b.pending_cloud.email &&
    a.account?.email === b.account?.email &&
    a.account?.phone === b.account?.phone
  );
}

export default function useAuthSession() {
  const [session, setSession] = useState(() => readAuthSession());

  const reread = useCallback(() => {
    const next = readAuthSession();
    setSession((prev) => (_sessionEqual(prev, next) ? prev : next));
  }, []);

  useEffect(() => {
    const onStorage = () => reread();
    const onHydrated = () => reread();
    const onAuthChanged = () => reread();
    const onVisible = () => {
      if (document.visibilityState === 'visible') reread();
    };
    window.addEventListener('storage', onStorage);
    window.addEventListener('nunba:storage_hydrated', onHydrated);
    window.addEventListener('nunba:auth_changed', onAuthChanged);
    document.addEventListener('visibilitychange', onVisible);
    // Same-tab same-window setItem doesn't fire 'storage'; poll once
    // per second — single localStorage read is microseconds, the
    // equality check above prevents React churn.
    const pollId = setInterval(reread, 1000);
    // First-mount catch-up (useStorageSync may have already fired).
    reread();
    return () => {
      window.removeEventListener('storage', onStorage);
      window.removeEventListener('nunba:storage_hydrated', onHydrated);
      window.removeEventListener('nunba:auth_changed', onAuthChanged);
      document.removeEventListener('visibilitychange', onVisible);
      clearInterval(pollId);
    };
  }, [reread]);

  return session;
}

// ────────────────────────────────────────────────────────────────────
// Phase 4 — centralised writers
// ────────────────────────────────────────────────────────────────────
//
// All identity-state writes flow through these named exports so the
// 14-site fragmentation (OtpAuthModal localStorage block, SocialContext
// guestRecover / guestRegister, LightYourHART seal, navbar logout,
// Demopage 401 invalidation, axiosFactory interceptor) collapses to
// four canonical operations.
//
// Each writer:
//   1. Performs the localStorage mutations in a deterministic order
//      (no half-state visible to other tabs mid-batch)
//   2. Dispatches the appropriate CustomEvent so useAuthSession's
//      reread fires immediately in every tab/component, not just on
//      the next 1s poll tick
//   3. Returns the resulting session shape (so callers can chain UI
//      navigation off the new identity without waiting for re-render)
//
// READERS still work unchanged after these land — Phase 5+ migrate
// the call sites one file per commit, each gated by cypress + jest.

/**
 * The phone number the account store returned at sign-in, decrypted, or null.
 * The checkout needs it: /makepayment looks the payer up by phone.
 */
export function readSessionPhone() {
  try {
    return decrypt(localStorage.getItem('phone_number')) || null;
  } catch {
    return null;
  }
}

/**
 * setSessionPhone — keep (or, with no phone, REMOVE) the sign-in phone.
 * Called on every cloud sign-in, so a response without a phone clears an
 * earlier account's phone instead of leaving it beside a new account's token.
 * Encrypted like user_id and email.  With no encryption key encrypt() returns
 * null and nothing is stored (never the text "null").
 */
export function setSessionPhone(phone) {
  const value = phone == null ? '' : String(phone).trim();
  const stored = value ? encrypt(value) : null;
  if (stored) {
    localStorage.setItem('phone_number', stored);
  } else {
    localStorage.removeItem('phone_number');
  }
}

/**
 * postDesktopSignInRecord — tell this desktop who is signed in.
 *
 * The one poster of the desktop's sign-in record (/api/storage/set, the
 * same route useStorageSync reads and writes).  Plain axios, not the
 * shared API clients: those delete the tab's token on any 401 and show
 * the "Session expired" banner, and a LAN browser or the hevolve.ai web
 * is refused here by design.  The 3 s timeout bounds the wait.
 *
 * Resolves true when the desktop answered 2xx, false on anything else;
 * it never rejects, so a caller can always go on.
 */
export function postDesktopSignInRecord(body) {
  // Started inside a promise so a throw while sending (no adapter, a
  // stubbed client) also resolves false instead of breaking the sign-in.
  return Promise.resolve()
    .then(() => axios.post('/api/storage/set', body, {timeout: 3000}))
    .then(() => true, () => false);
}

/**
 * writeCloudLogin — the localStorage keys that make this window a cloud
 * sign-in: the token, the encrypted user_id and email, and no guest or
 * pending_cloud_* key (they are mutually exclusive states).
 *
 * The one writer of that keyset, for a new sign-in (setAuthFromOtp) and for
 * a window that takes the desktop's login (useStorageSync's hydrate), so
 * both end up the same.  Only writes: it never posts to the desktop and
 * fires no event; each caller does what its own case needs.
 */
export function writeCloudLogin({access_token, user_id, email}) {
  localStorage.setItem('access_token', String(access_token));
  // Encrypted (CryptoJS.AES) — Agent.js:194 expects these to be encrypted.
  const enc_user = encrypt(String(user_id));
  if (enc_user) localStorage.setItem('user_id', enc_user);
  if (email) {
    const enc_email = encrypt(String(email));
    if (enc_email) localStorage.setItem('email_address', enc_email);
  }
  ['guest_mode', 'guest_user_id', 'guest_name', 'guest_name_verified',
   'pending_cloud_user_id', 'pending_cloud_email'].forEach((k) =>
    localStorage.removeItem(k));
}

/**
 * setAuthFromOtp — completes a successful Kong OTP verify.
 * Replaces the localStorage block in OtpAuthModal.js:316-336.
 *
 * Encrypts the cloud user_id, email, refresh_token at the boundary
 * (single import of CryptoJS / encrypt) so the rest of the codebase
 * never sees raw cloud PII at rest.  Clears any prior guest_* and
 * pending_cloud_* sentinels so the auto-guest-register useEffect
 * skips and the partial-state hint disappears.
 *
 * Async: the desktop is told the new token BEFORE the tab stores it.
 * The page's first calls with a new token go to the desktop's social
 * API, which knows a cloud token only once this record is in its users
 * table; storing first lost that race and the 401 deleted the token
 * (2026-11-24, twice).  A refused or slow post never blocks the sign-in.
 */
export async function setAuthFromOtp(payload) {
  if (!payload || !payload.access_token || !payload.user_id) {
    throw new Error('setAuthFromOtp: payload must include access_token + user_id');
  }
  const {
    access_token,
    user_id,
    email_address,
    refresh_token,
    expires_in,
    phone_number,
  } = payload;

  // sign_in: only a sign-in changes the desktop's login (app.py set_storage);
  // the page's other posts that carry a login never replace it (13 Dec).
  const record = {user_id: String(user_id), access_token: String(access_token), sign_in: true};
  if (email_address && !['undefined', 'null'].includes(String(email_address))) {
    record.email = String(email_address);
  }
  // A desktop slower than the 3 s bound is asked once more: the page's later
  // posts carry no sign-in mark, so they no longer repair a missed one
  // (review rv_login1213 M2).
  if (!(await postDesktopSignInRecord(record))) await postDesktopSignInRecord(record);

  writeCloudLogin({access_token, user_id, email: email_address});
  if (expires_in != null) {
    localStorage.setItem('expire_token', String(expires_in));
  }
  if (refresh_token) {
    const enc_refresh = encrypt(String(refresh_token));
    if (enc_refresh) localStorage.setItem('refresh_token', enc_refresh);
  }
  setSessionPhone(phone_number);

  try {
    window.dispatchEvent(new CustomEvent('nunba:auth_changed', {
      detail: {source: 'otp_login', user_id: String(user_id)},
    }));
  } catch (_e) { /* same-origin, never throws */ }
  return readAuthSession();
}

/**
 * setGuestIdentity — completes a guest_register / guest_recover.
 * Replaces the localStorage blocks in:
 *   - SocialContext.js:131-150 (guestRecover success)
 *   - SocialContext.js:146-160 (guestRegister fallback)
 *   - SocialContext.js:202-203, 243-245, 282-283 (silent re-auth)
 *   - Demopage.js:255-257 (guest auto-refresh useEffect)
 *
 * `token` is HARTOS-issued guest JWT.  user_id is the raw guest id
 * (not encrypted — guest mode is local-only, no PII at rest).
 */
export function setGuestIdentity(payload) {
  if (!payload || !payload.user_id) {
    throw new Error('setGuestIdentity: payload must include user_id');
  }
  const {user_id, token, guest_name} = payload;

  if (token) localStorage.setItem('access_token', String(token));
  localStorage.setItem('guest_mode', 'true');
  localStorage.setItem('guest_user_id', String(user_id));
  localStorage.setItem('social_user_id', String(user_id));
  localStorage.setItem('hevolve_access_id', String(user_id));
  if (guest_name) localStorage.setItem('guest_name', String(guest_name));
  localStorage.setItem('guest_name_verified', 'true');

  try {
    window.dispatchEvent(new CustomEvent('nunba:auth_changed', {
      detail: {source: 'guest_register', user_id: String(user_id)},
    }));
  } catch (_e) { /* same-origin */ }
  return readAuthSession();
}

/**
 * clearAuth — full logout.
 * Replaces:
 *   - navbar.js:33-37 + navbarlite.js:33-37 (LogOutUser)
 *   - Demopage.js:3184-3186 + Demopage.js:3695-3702 (401 invalidation)
 *   - axiosFactory.js:127 (401 interceptor)
 *
 * Atomically removes every key the canonical session reads.  Does
 * NOT touch unrelated keys (nunba_media_mode, hart_sealed once
 * sealed — HART node identity persists across logout for the same
 * device).
 *
 * Also clears the sign-in on the desktop's record (user_data.json via
 * /api/storage/set, '' = clear).  That record decides who owns the
 * desktop, and the server keeps a signed-in user when a page posts the
 * 'guest' placeholder, so sign-out is the one place that clears it.
 * Sent through postDesktopSignInRecord (plain axios, no error banner).
 *
 * The page's keys go at once, so the page signs out even if the desktop
 * is down.  Returns a promise of the session that resolves once the
 * desktop has answered the clear (or the 3 s bound passed); it never
 * rejects.  The guest press in the login dialog waits for it, so the
 * guest is written only after the desktop's record is empty.
 */
export function clearAuth() {
  const AUTH_KEYS = [
    'access_token',
    'refresh_token',
    'expire_token',
    'user_id',
    'email_address',
    'guest_mode',
    'guest_user_id',
    'guest_name_verified',
    'social_user_id',
    'hevolve_access_id',
    'pending_cloud_user_id',
    'pending_cloud_email',
    'phone_number',
  ];
  AUTH_KEYS.forEach((k) => localStorage.removeItem(k));
  // Note: guest_name + hart_sealed/hart_name/hart_emoji/hart_language
  // deliberately NOT cleared — HART node identity persists across
  // logout per the 4-layer identity model (HART node + cloud account
  // co-exist; logging out of cloud doesn't dissolve the HART node).

  const cleared = postDesktopSignInRecord(
    {user_id: '', access_token: '', email: ''});

  try {
    window.dispatchEvent(new CustomEvent('nunba:auth_changed', {
      detail: {source: 'logout'},
    }));
  } catch (_e) { /* same-origin */ }
  return cleared.then(() => readAuthSession());
}

/**
 * setAccessToken — pure access-token refresh.
 * Replaces:
 *   - SocialContext.js:208 (renewToken success — proactive JWT refresh
 *     interval at line 195)
 *   - OtpAuthModal.js:395-396 (renewToken function)
 *
 * Narrow: writes ONLY access_token; does NOT touch user_id, guest_*,
 * hart_*, or any other key.  Token refresh is a credential-rotation
 * operation, not an identity change — clobbering other keys would
 * break the very session being refreshed.  Dispatches
 * nunba:auth_changed with source='token_refresh' so the canonical
 * session re-reads + re-emits to subscribers.
 */
export function setAccessToken(token) {
  if (!token) return readAuthSession();
  localStorage.setItem('access_token', String(token));
  try {
    window.dispatchEvent(new CustomEvent('nunba:auth_changed', {
      detail: {source: 'token_refresh'},
    }));
  } catch (_e) { /* same-origin */ }
  return readAuthSession();
}

/**
 * clearAccessTokenForExpiry — 401 invalidation, preserves recovery state.
 * Replaces axiosFactory.js:127-128.
 *
 * Narrow: removes ONLY access_token + dispatches the legacy
 * 'auth:expired' event (NOT 'nunba:auth_changed') so SocialContext's
 * silent-recovery listener at SocialContext:272-294 still fires.
 * Does NOT touch refresh_token, guest_*, or hart_* — silent recovery
 * needs the guest credentials to re-register.
 *
 * If silent recovery fails (e.g. JWT permanently invalidated server-
 * side), SocialContext upgrades to the full clearAuth() flow.
 */
export function clearAccessTokenForExpiry() {
  // The refused login rides on the event, so useStorageSync can tell the
  // desktop's own login apart from it (13 Dec: a tab's older login).
  const refused = localStorage.getItem('access_token') || '';
  localStorage.removeItem('access_token');
  try {
    window.dispatchEvent(new CustomEvent('auth:expired', {detail: {token: refused}}));
  } catch (_e) { /* same-origin */ }
  return readAuthSession();
}

/**
 * canRegisterGuestForSeal: may a guest account be minted now?
 *
 * Guards every silent guest mint: the HART ceremony asks it, and so does
 * silentGuestRefresh, the one entry point of every other silent caller
 * (SocialContext's expired-token mount, guest restore and 401 handler,
 * Demopage's mount auto-refresh).  A guest is minted over a cloud account
 * only by the person's own press in the login dialog, which signs the
 * account out first.
 *
 * Yes only when there is no token AND no cloud identity left behind.  Two
 * ways a cloud user reaches a mint without a token:
 *   - useStorageSync writes `pending_cloud_user_id` when user_data.json has a
 *     user_id but no access_token, so that nothing creates "a fresh HART guest
 *     over the cloud identity"; Demopage's auto-refresh honours it.
 *   - a 401 runs clearAccessTokenForExpiry, which removes ONLY access_token,
 *     so the encrypted `user_id` stays and no pending flag is set.  Agent.js
 *     shows the ceremony to any unsealed user, cloud users included.
 * A guest registered over either would overwrite guest_user_id /
 * social_user_id / hevolve_access_id, and /api/hart/seal would bind the name
 * to the guest permanently, so the cloud account could never claim it.
 *
 * Reads the keys themselves rather than readAuthSession().status:
 * useStorageSync also sets guest_mode + guest_user_id in the pending state, so
 * the status resolves to 'guest', not 'pending'.  The raw `user_id` key counts
 * by presence: refusing on one that fails to decrypt is safe, minting a guest
 * over it is not.
 */
export function canRegisterGuestForSeal() {
  try {
    if (localStorage.getItem('access_token')) return false;
    if (localStorage.getItem('user_id')) return false;
  } catch { return false; }
  return !readAuthSession().pending_cloud.user_id;
}

/**
 * silentGuestRefresh — fetch a fresh guest JWT without nuking the session.
 *
 * Single canonical entry-point for the guest-token-refresh flow.
 * Replaces the parallel call sites that each open-coded the same dance:
 *   - Demopage.js:396        auto-refresh useEffect (mount, token missing)
 *   - SocialContext.js       expired-token mount, guest restore, handleExpiry
 *
 * Never mints over a cloud account: when canRegisterGuestForSeal refuses
 * (a token, or a cloud user_id or pending_cloud_user_id left behind) it
 * returns null and writes nothing, so an expired account shows the sign-in
 * screen instead of quietly becoming the guest (2026-11-24).
 *
 * Path:
 *   1. Read guest_name + device_id from localStorage (+ getStableDeviceId
 *      fallback when device_id is missing)
 *   2. POST /auth/guest-register — idempotent on device_id (api.py:207),
 *      returns the EXISTING guest user with a fresh JWT
 *   3. setGuestIdentity(...) on success (canonical writer; fires
 *      nunba:auth_changed so every other consumer re-reads)
 *   4. Returns {token, user_id, existing} or null on failure
 *
 * Why guest-register and NOT guest-recover:
 *   /auth/guest-recover (HARTOS api.py:272) requires the 6-word
 *   recovery_code, NOT device_id+display_name.  SocialContext historically
 *   called it with the wrong payload and silently failed via
 *   `.catch(() => {})` — silent-recovery there was a no-op.  This helper
 *   uses guest-register's idempotent device_id path which is what
 *   actually mints a fresh JWT against an existing guest user.
 *
 * Imports are lazy (require, not ES6 import) to break the known cycle
 * axiosFactory ← socialApi ← SocialContext ← useAuthSession — same
 * pattern Phase 5 axiosFactory.js:23-37 uses.
 *
 * Returns null and does NOT throw on:
 *   - A cloud account's keys present (canRegisterGuestForSeal refuses)
 *   - Guest mode not active (no guest_name)
 *   - Network failure
 *   - Backend returning a non-OK status
 * Callers should treat null as "couldn't refresh — fall back to login UX".
 */
export async function silentGuestRefresh({ guestName: explicitName } = {}) {
  if (!canRegisterGuestForSeal()) return null;
  // `guestName` is for the HART ceremony, which seals BEFORE guest_name is
  // in localStorage (applyHartSeal back-fills it afterwards): it registers
  // the guest under the name being sealed so the seal can carry a bearer.
  // Every other caller leaves it out and refreshes the stored guest.
  const startedGuestName = localStorage.getItem('guest_name');
  const guestName = explicitName || (() => {
    try { return localStorage.getItem('guest_name'); } catch { return null; }
  })();
  if (!guestName) return null;

  let authApi;
  let getStableDeviceId;
  try {
    authApi = require('../services/socialApi').authApi;
    getStableDeviceId = require('../utils/deviceId').getStableDeviceId;
  } catch (_e) {
    return null;  // Modules not loaded (test env without the boundary)
  }

  let deviceId = null;
  try {
    deviceId = (typeof getStableDeviceId === 'function')
      ? await getStableDeviceId()
      : null;
  } catch { /* fall through with null */ }

  try {
    const res = await authApi.guestRegister({
      guest_name: guestName,
      device_id: deviceId || undefined,
    });
    const { user, token, existing } = res?.data || {};
    if (!token || !user?.id) return null;
    // A login, or another refresh, wins over this old request: the gate
    // at the top is asked again now the request is back.
    if (!canRegisterGuestForSeal() ||
        localStorage.getItem('guest_name') !== startedGuestName) return null;
    setGuestIdentity({
      user_id: user.id,
      token,
      guest_name: guestName,
    });
    return { token, user_id: user.id, existing: !!existing };
  } catch (_e) {
    return null;
  }
}

/**
 * applyHartSeal — completes HART onboarding.
 * Replaces LightYourHART.js:1036 + 1107.
 *
 * Sets the four hart_* keys AND back-fills guest_name (Agent.js's
 * handleHartComplete:111 sets it as a side-effect; consolidating
 * here removes the parallel write).  Fires 'nunba:storage_hydrated'
 * (same event Phase 3a Agent.js listens for) so the HART gate
 * flips synchronously on the dispatching tab.
 */
export function applyHartSeal(payload) {
  if (!payload) return readAuthSession();
  const {name, emoji, language, tag} = payload;

  localStorage.setItem('hart_sealed', 'true');
  if (name) localStorage.setItem('hart_name', String(name));
  if (emoji) localStorage.setItem('hart_emoji', String(emoji));
  if (language) localStorage.setItem('hart_language', String(language));
  // hart_tag: free-form discriminator written by LightYourHART.js:1034
  // (used by SettingsPage for display).  Optional; only written when
  // provided so re-seal calls don't clobber.
  if (tag) localStorage.setItem('hart_tag', String(tag));
  // Back-fill guest_name if not already set — Agent.js handleHartComplete
  // relied on this for the auto-guest-refresh path.
  if (name && !localStorage.getItem('guest_name')) {
    localStorage.setItem('guest_name', String(name));
  }
  // Ensure guest_mode is on so auto-refresh works after restart
  // (Agent.js:114-116 used to do this inline).
  if (!localStorage.getItem('guest_mode')) {
    localStorage.setItem('guest_mode', 'true');
  }

  try {
    window.dispatchEvent(new CustomEvent('nunba:storage_hydrated', {
      detail: {
        hydrated_keys: ['hart_sealed', 'hart_name', 'hart_emoji', 'hart_language'],
        source: 'hart_seal',
      },
    }));
  } catch (_e) { /* same-origin */ }
  return readAuthSession();
}
