/**
 * useAuthSession.test.js — Phase 1 read-model coverage.
 *
 * Every localStorage shape we know exists in the wild today gets a
 * test case here.  When a Phase 2 reader migration breaks, this file
 * is the canonical reference for "what should the hook have returned
 * given THIS localStorage state".
 *
 * Cases covered:
 *   • cold-start (empty localStorage)
 *   • guest (HART-sealed, no cloud token)
 *   • guest (HART-not-sealed, fresh install)
 *   • cloud (full signin via OtpAuthModal)
 *   • partial-cloud (user_data.json had user_id+email, no token —
 *     useStorageSync wrote pending_cloud_* sentinel)
 *   • cloud-with-corrupt-encryption (decrypt throws — falls back gracefully)
 *   • cloud + hart-sealed (both identities co-exist, 4-layer model)
 *   • event-driven reactivity (storage / nunba:storage_hydrated /
 *     nunba:auth_changed / visibilitychange / 1s poll)
 *   • identity equality short-circuit (no setState when nothing changed)
 */
import {renderHook, act} from '@testing-library/react';

// Mock the encryption util so we don't depend on REACT_APP_SECRET_KEY
// being set in jest's process.env (the CRA bundle bakes a literal
// fallback "change-me-to-a-random-string" at build time, but
// jest runs against raw source where the env var is empty so
// CryptoJS.AES round-trips return null).  The mock uses an "ENC:"
// prefix marker — decrypt recognises it and returns the cleartext.
jest.mock('../../utils/encryption', () => ({
  __esModule: true,
  encrypt: (v) => (v == null ? null : `ENC:${String(v)}`),
  decrypt: (v) => {
    if (!v || typeof v !== 'string') return null;
    if (!v.startsWith('ENC:')) return null; // corrupt ciphertext
    return v.slice(4);
  },
}));

// Neither writer may tell the desktop through the shared clients (their 401
// handler deletes the token); the mock lets the tests check that.
jest.mock('../../services/socialApi', () => ({
  __esModule: true,
  chatApi: {post: jest.fn(() => Promise.resolve({}))},
}));

// setAuthFromOtp tells the desktop the new token through plain axios
// BEFORE it stores it, and clearAuth sends its '' clear the same way; the
// mock answers 200 unless a test says otherwise.
jest.mock('axios', () => ({
  __esModule: true,
  default: {post: jest.fn(() => Promise.resolve({status: 200, data: {}}))},
}));
const axios = require('axios').default;

const useAuthSession = require('../../hooks/useAuthSession').default;
const {
  readAuthSession,
  setAuthFromOtp,
  setGuestIdentity,
  clearAuth,
  applyHartSeal,
  setAccessToken,
  clearAccessTokenForExpiry,
} = require('../../hooks/useAuthSession');
const {encrypt} = require('../../utils/encryption');

const ENC_USER_ID = encrypt('10202');
const ENC_EMAIL = encrypt('Sales@hertzai.com');

beforeEach(() => {
  localStorage.clear();
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

describe('readAuthSession — pure read model', () => {
  test('cold-start returns unauthenticated', () => {
    const s = readAuthSession();
    expect(s.status).toBe('unauthenticated');
    expect(s.identity.user_id).toBeNull();
    expect(s.identity.email).toBeNull();
    expect(s.tokens.cloud).toBeNull();
    expect(s.hart.sealed).toBe(false);
    expect(s.isAuthenticated).toBe(false);
  });

  test('guest sealed — full HART identity, no cloud token', () => {
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'guest-abc-123');
    localStorage.setItem('social_user_id', 'guest-abc-123');
    localStorage.setItem('hevolve_access_id', 'guest-abc-123');
    localStorage.setItem('guest_name', 'Radiant.Green.lawliet');
    localStorage.setItem('guest_name_verified', 'true');
    localStorage.setItem('hart_sealed', 'true');
    localStorage.setItem('hart_name', 'Radiant.Green.lawliet');
    localStorage.setItem('hart_emoji', '🌿');
    localStorage.setItem('hart_language', 'en');
    localStorage.setItem('agentname', 'Hevolve');

    const s = readAuthSession();
    expect(s.status).toBe('guest');
    expect(s.identity.user_id).toBe('guest-abc-123');
    expect(s.identity.display_name).toBe('Radiant.Green.lawliet');
    expect(s.identity.agentname).toBe('Hevolve');
    expect(s.hart.sealed).toBe(true);
    expect(s.hart.name).toBe('Radiant.Green.lawliet');
    expect(s.hart.emoji).toBe('🌿');
    expect(s.hart.language).toBe('en');
    expect(s.tokens.cloud).toBeNull();
    expect(s.isAuthenticated).toBe(true);
  });

  test('guest unsealed — fresh install, no HART onboarding yet', () => {
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'fresh-guest-uuid');
    const s = readAuthSession();
    expect(s.status).toBe('guest');
    expect(s.identity.user_id).toBe('fresh-guest-uuid');
    expect(s.hart.sealed).toBe(false);
    expect(s.identity.display_name).toBeNull();
  });

  test('cloud full signin — OtpAuthModal post-verify state', () => {
    localStorage.setItem('access_token', 'BD7VN69uQsFgG0nStDhYCQmRM5MgYs0o');
    localStorage.setItem('refresh_token', 'enc-refresh-blob');
    localStorage.setItem('user_id', ENC_USER_ID);
    localStorage.setItem('email_address', ENC_EMAIL);
    localStorage.setItem('agentname', 'Hevolve');
    localStorage.setItem('hevolve_access_id', '10202');

    const s = readAuthSession();
    expect(s.status).toBe('cloud');
    expect(s.identity.user_id).toBe('10202');
    expect(s.identity.email).toBe('Sales@hertzai.com');
    expect(s.identity.agentname).toBe('Hevolve');
    expect(s.tokens.cloud).toBe('BD7VN69uQsFgG0nStDhYCQmRM5MgYs0o');
    expect(s.isAuthenticated).toBe(true);
  });

  test('partial-cloud — useStorageSync sentinel (user_data.json had id+email, no token)', () => {
    // No access_token, no encrypted user_id.  useStorageSync wrote
    // the partial-state sentinels after seeing /api/storage/get/* had
    // user_id + email but access_token=null.
    localStorage.setItem('pending_cloud_user_id', '10202');
    localStorage.setItem('pending_cloud_email', 'Sales@hertzai.com');
    localStorage.setItem('agentname', 'Hevolve');

    const s = readAuthSession();
    expect(s.status).toBe('pending');
    expect(s.identity.user_id).toBe('10202');
    expect(s.identity.email).toBe('Sales@hertzai.com');
    expect(s.pending_cloud.user_id).toBe('10202');
    expect(s.pending_cloud.email).toBe('Sales@hertzai.com');
    expect(s.tokens.cloud).toBeNull();
    expect(s.isAuthenticated).toBe(false);
  });

  test('cloud token present but encrypted user_id is corrupt — falls back to unauthenticated, not crash', () => {
    localStorage.setItem('access_token', 'valid-token');
    localStorage.setItem('user_id', 'NOT-VALID-CIPHERTEXT');
    localStorage.setItem('email_address', 'ALSO-CORRUPT');
    // Decrypt returns null for corrupt input (encryption.js:18 try/catch).
    // Without a decrypt-able cloud user_id, status falls to unauthenticated
    // rather than crashing or returning half-state.  This guards the
    // post-ENCRYPTION_KEY-rotation regression case where ciphertext
    // doesn't match the bundle's bake-in key.
    const s = readAuthSession();
    expect(s.status).toBe('unauthenticated');
    expect(s.identity.user_id).toBeNull();
  });

  test('cloud + hart-sealed — 4-layer identity (cloud + HART node co-exist)', () => {
    localStorage.setItem('access_token', 'cloud-token');
    localStorage.setItem('user_id', ENC_USER_ID);
    localStorage.setItem('email_address', ENC_EMAIL);
    localStorage.setItem('agentname', 'Hevolve');
    // HART node identity persists alongside cloud — no squash.
    localStorage.setItem('hart_sealed', 'true');
    localStorage.setItem('hart_name', 'Radiant.Green.lawliet');
    localStorage.setItem('guest_name', 'Radiant.Green.lawliet');

    const s = readAuthSession();
    expect(s.status).toBe('cloud'); // cloud wins for status
    expect(s.identity.user_id).toBe('10202');
    expect(s.identity.email).toBe('Sales@hertzai.com');
    expect(s.identity.hart_node).toBe('Radiant.Green.lawliet'); // co-exists
    expect(s.hart.sealed).toBe(true); // HART seal preserved
    expect(s.hart.name).toBe('Radiant.Green.lawliet');
    expect(s.identity.display_name).toBe('Radiant.Green.lawliet');
  });

  test('guest_mode=true but guest_user_id missing — falls through (not guest)', () => {
    // Anomalous state — log out flow that cleared guest_user_id but
    // forgot to clear guest_mode.  Should NOT report status='guest'
    // because there's no identity to authenticate against.
    localStorage.setItem('guest_mode', 'true');
    const s = readAuthSession();
    expect(s.status).toBe('unauthenticated');
    expect(s.identity.user_id).toBeNull();
  });

  // 2026-11-24: a 401 removed the account's token and left its user_id; the
  // desktop's hardware guest id and the HART seal's guest_mode sat beside it,
  // so the page read 'guest', posted the guest id, and the desktop's owner
  // became the guest.  An account with no token signs in again.
  test('a cloud user_id left with no token is pending, never guest, even beside guest_mode and a guest id', () => {
    localStorage.setItem('user_id', ENC_USER_ID);
    localStorage.setItem('email_address', ENC_EMAIL);
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'hw-guest-1');
    localStorage.setItem('guest_name', 'Radiant.Green.buildra');

    const s = readAuthSession();
    expect(s.status).toBe('pending');
    expect(s.identity.user_id).toBe('10202');
    expect(s.identity.email).toBe('Sales@hertzai.com');
    expect(s.tokens.cloud).toBeNull();
    expect(s.tokens.hartos_local).toBeNull();
    expect(s.isAuthenticated).toBe(false);
  });

  test('a cloud user_id left with no token and no guest keys is pending, not unauthenticated', () => {
    localStorage.setItem('user_id', ENC_USER_ID);
    expect(readAuthSession().status).toBe('pending');
  });

  test('a user_id that does not decrypt does not make pending: the guest still reads as guest', () => {
    localStorage.setItem('user_id', 'NOT-VALID-CIPHERTEXT');
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'hw-guest-1');
    expect(readAuthSession().status).toBe('guest');
  });
});

// The login dialog names the account whose keys are still here, so the
// person can sign in again as it instead of only being offered the guest.
describe('readAuthSession: account', () => {
  // The sign-out below must not leave a recorded post for later tests.
  afterEach(() => {
    require('../../services/socialApi').chatApi.post.mockClear();
    axios.post.mockClear();
  });

  test('after a 401: the email and phone left behind', () => {
    localStorage.setItem('user_id', ENC_USER_ID);
    localStorage.setItem('email_address', ENC_EMAIL);
    localStorage.setItem('phone_number', encrypt('+919000000001'));
    expect(readAuthSession().account).toEqual({
      email: 'Sales@hertzai.com', phone: '+919000000001',
    });
  });

  test("in useStorageSync's pending state: the pending email", () => {
    localStorage.setItem('pending_cloud_user_id', '10202');
    localStorage.setItem('pending_cloud_email', 'Sales@hertzai.com');
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', '10202');
    expect(readAuthSession().account).toEqual({
      email: 'Sales@hertzai.com', phone: null,
    });
  });

  test('signed in: the account is named too', () => {
    localStorage.setItem('access_token', 'kong-tok');
    localStorage.setItem('user_id', ENC_USER_ID);
    localStorage.setItem('email_address', ENC_EMAIL);
    const s = readAuthSession();
    expect(s.status).toBe('cloud');
    expect(s.account).toEqual({email: 'Sales@hertzai.com', phone: null});
  });

  test('a guest with no account keys has no account', () => {
    localStorage.setItem('access_token', 'guest-jwt');
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'g-1');
    expect(readAuthSession().account).toBeNull();
  });

  test("an email stored as the text 'undefined' is no email", () => {
    localStorage.setItem('user_id', ENC_USER_ID);
    localStorage.setItem('email_address', encrypt('undefined'));
    localStorage.setItem('phone_number', encrypt('9000000001'));
    expect(readAuthSession().account).toEqual({email: null, phone: '9000000001'});
  });

  test('after a sign-out there is no account', async () => {
    localStorage.setItem('user_id', ENC_USER_ID);
    localStorage.setItem('email_address', ENC_EMAIL);
    localStorage.setItem('phone_number', encrypt('9000000001'));
    const next = await clearAuth();
    expect(next.account).toBeNull();
  });

  test('a phone change alone reaches the hook', () => {
    localStorage.setItem('user_id', ENC_USER_ID);
    localStorage.setItem('email_address', ENC_EMAIL);
    const {result} = renderHook(() => useAuthSession());
    expect(result.current.account.phone).toBeNull();
    localStorage.setItem('phone_number', encrypt('9000000001'));
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(result.current.account.phone).toBe('9000000001');
  });
});

describe('useAuthSession — hook reactivity', () => {
  test('renders initial session synchronously on mount', () => {
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'g-1');
    const {result} = renderHook(() => useAuthSession());
    expect(result.current.status).toBe('guest');
    expect(result.current.identity.user_id).toBe('g-1');
  });

  test('re-reads on nunba:storage_hydrated event', () => {
    const {result} = renderHook(() => useAuthSession());
    expect(result.current.status).toBe('unauthenticated');

    act(() => {
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'late-guest');
      window.dispatchEvent(new Event('nunba:storage_hydrated'));
    });
    expect(result.current.status).toBe('guest');
    expect(result.current.identity.user_id).toBe('late-guest');
  });

  test('re-reads on nunba:auth_changed event (OtpAuthModal post-verify)', () => {
    const {result} = renderHook(() => useAuthSession());

    act(() => {
      localStorage.setItem('access_token', 'fresh-token');
      localStorage.setItem('user_id', ENC_USER_ID);
      localStorage.setItem('email_address', ENC_EMAIL);
      window.dispatchEvent(new CustomEvent('nunba:auth_changed', {
        detail: {source: 'otp_login', user_id: '10202'},
      }));
    });
    expect(result.current.status).toBe('cloud');
    expect(result.current.identity.user_id).toBe('10202');
  });

  test('1s poll catches same-tab setItem that did not fire storage event', () => {
    const {result} = renderHook(() => useAuthSession());
    expect(result.current.status).toBe('unauthenticated');

    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'poll-detected');
    // No event fired — only the poll should catch this.
    act(() => {
      jest.advanceTimersByTime(1100);
    });
    expect(result.current.status).toBe('guest');
    expect(result.current.identity.user_id).toBe('poll-detected');
  });

  test('identity-equal re-read does not create a new session object (referential stability)', () => {
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'stable-guest');
    const {result} = renderHook(() => useAuthSession());
    const first = result.current;

    // Fire several no-op rereads.
    act(() => {
      window.dispatchEvent(new Event('nunba:storage_hydrated'));
      window.dispatchEvent(new Event('storage'));
      jest.advanceTimersByTime(3500);
    });
    // localStorage didn't change — hook should return the SAME object,
    // not a fresh-but-equal one.  This is what prevents downstream
    // consumers from re-rendering on every poll tick.
    expect(result.current).toBe(first);
  });

  test('re-reads on document visibilitychange returning visible', () => {
    const {result} = renderHook(() => useAuthSession());

    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => 'visible',
    });
    act(() => {
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'visibility-detected');
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(result.current.status).toBe('guest');
  });
});

// ── Phase 4 — writer surface ───────────────────────────────────────
describe('writers — Phase 4 centralised mutation surface', () => {
  describe('setAuthFromOtp', () => {
    test('writes encrypted user_id + email + refresh_token, raw access_token, fires nunba:auth_changed', async () => {
      const handler = jest.fn();
      window.addEventListener('nunba:auth_changed', handler);
      try {
        const next = await setAuthFromOtp({
          access_token: 'kong-bearer-xyz',
          user_id: 10202,
          email_address: 'Sales@hertzai.com',
          refresh_token: 'refresh-xyz',
          expires_in: 3600,
        });
        expect(localStorage.getItem('access_token')).toBe('kong-bearer-xyz');
        expect(localStorage.getItem('user_id')).toBe(encrypt('10202'));
        expect(localStorage.getItem('email_address')).toBe(encrypt('Sales@hertzai.com'));
        expect(localStorage.getItem('refresh_token')).toBe(encrypt('refresh-xyz'));
        expect(localStorage.getItem('expire_token')).toBe('3600');
        expect(next.status).toBe('cloud');
        expect(next.identity.user_id).toBe('10202');
        expect(next.identity.email).toBe('Sales@hertzai.com');
        expect(handler).toHaveBeenCalledTimes(1);
        const evt = handler.mock.calls[0][0];
        expect(evt.detail.source).toBe('otp_login');
        expect(evt.detail.user_id).toBe('10202');
      } finally {
        window.removeEventListener('nunba:auth_changed', handler);
      }
    });

    test('clears prior guest_* AND pending_cloud_* sentinels (mutual exclusion)', async () => {
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'old-guest');
      localStorage.setItem('guest_name_verified', 'true');
      localStorage.setItem('pending_cloud_user_id', '10202');
      localStorage.setItem('pending_cloud_email', 'Sales@hertzai.com');

      await setAuthFromOtp({
        access_token: 'tok',
        user_id: 10202,
        email_address: 'Sales@hertzai.com',
      });

      expect(localStorage.getItem('guest_mode')).toBeNull();
      expect(localStorage.getItem('guest_user_id')).toBeNull();
      expect(localStorage.getItem('guest_name_verified')).toBeNull();
      expect(localStorage.getItem('pending_cloud_user_id')).toBeNull();
      expect(localStorage.getItem('pending_cloud_email')).toBeNull();
    });

    test('rejects when payload missing access_token or user_id', async () => {
      axios.post.mockClear();
      await expect(setAuthFromOtp({})).rejects.toThrow(/access_token/);
      await expect(setAuthFromOtp({access_token: 'x'})).rejects.toThrow(/user_id/);
      await expect(setAuthFromOtp({user_id: 1})).rejects.toThrow(/access_token/);
      expect(axios.post).not.toHaveBeenCalled();
    });
  });

  // 2026-11-24: the page sent a new Kong token to the desktop's social API
  // before the desktop had stored it; the API answered 401 and the page's
  // 401 handler deleted the token, twice in one day.  The sign-in now tells
  // the desktop first and stores the token after.
  describe('setAuthFromOtp tells the desktop the token before storing it', () => {
    beforeEach(() => axios.post.mockClear());

    test('access_token is not stored until the desktop post has answered', async () => {
      let answer;
      axios.post.mockImplementationOnce(() => new Promise((r) => { answer = r; }));
      const pending = setAuthFromOtp({
        access_token: 'kong-new', user_id: 10202, email_address: 'Sales@hertzai.com',
      });
      await Promise.resolve();
      expect(localStorage.getItem('access_token')).toBeNull();
      answer({status: 200, data: {}});
      await pending;
      expect(localStorage.getItem('access_token')).toBe('kong-new');
    });

    test('the post carries the token, id and email in its body, plain axios, 3 s bound', async () => {
      await setAuthFromOtp({
        access_token: 'kong-new', user_id: 10202, email_address: 'Sales@hertzai.com',
      });
      expect(axios.post).toHaveBeenCalledTimes(1);
      const [url, body, config] = axios.post.mock.calls[0];
      expect(url).toBe('/api/storage/set');
      // sign_in: only a sign-in changes the desktop's login (13 Dec).
      expect(body).toEqual({
        user_id: '10202', access_token: 'kong-new', email: 'Sales@hertzai.com',
        sign_in: true,
      });
      expect(config).toEqual({timeout: 3000});
      // Not the shared client: its 401 handler would delete the tab's token.
      expect(require('../../services/socialApi').chatApi.post).not.toHaveBeenCalled();
    });

    test('an email the verify answer did not carry is not posted as text', async () => {
      await setAuthFromOtp({access_token: 'kong-new', user_id: 10202, email_address: 'undefined'});
      expect(axios.post.mock.calls[0][1]).toEqual({
        user_id: '10202', access_token: 'kong-new', sign_in: true,
      });
    });

    test.each([
      ['a 404 (the hevolve.ai web)', {response: {status: 404}}],
      ['a 401 (a LAN browser)', {response: {status: 401}}],
      ['a network error', new Error('Network Error')],
      ['the 3 s timeout', Object.assign(new Error('timeout of 3000ms exceeded'), {code: 'ECONNABORTED'})],
    ])('the sign-in still completes after %s', async (_label, failure) => {
      axios.post.mockImplementationOnce(() => Promise.reject(failure));
      const next = await setAuthFromOtp({
        access_token: 'kong-new', user_id: 10202, email_address: 'Sales@hertzai.com',
      });
      expect(localStorage.getItem('access_token')).toBe('kong-new');
      expect(next.status).toBe('cloud');
    });

    test('a sign-in post the desktop did not answer in time is sent once more', async () => {
      // Only a sign-in changes the desktop's login (app.py set_storage,
      // 13 Dec): the page's later posts no longer repair a missed one.
      axios.post.mockClear();
      axios.post.mockImplementationOnce(() => Promise.reject(
        Object.assign(new Error('timeout of 3000ms exceeded'), {code: 'ECONNABORTED'})));
      await setAuthFromOtp({access_token: 'kong-new', user_id: 10202});
      expect(axios.post).toHaveBeenCalledTimes(2);
      expect(axios.post.mock.calls[1][1]).toEqual({
        user_id: '10202', access_token: 'kong-new', sign_in: true,
      });
    });

    test('in a guest tab a refused post still leaves the new account signed in, with no guest token', async () => {
      localStorage.setItem('access_token', 'guest-jwt-old');
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'g_02d1');
      const expired = jest.fn();
      window.addEventListener('auth:expired', expired);
      try {
        axios.post.mockImplementationOnce(() => Promise.reject({response: {status: 401}}));
        await setAuthFromOtp({
          access_token: 'kong-new', user_id: 10202, email_address: 'Sales@hertzai.com',
        });
        expect(expired).not.toHaveBeenCalled();
        expect(localStorage.getItem('access_token')).toBe('kong-new');
        expect(localStorage.getItem('guest_mode')).toBeNull();
        expect(localStorage.getItem('guest_user_id')).toBeNull();
        expect(readAuthSession().status).toBe('cloud');
      } finally {
        window.removeEventListener('auth:expired', expired);
      }
    });
  });

  describe('setGuestIdentity', () => {
    test('writes guest_* keyset, fires nunba:auth_changed with source=guest_register', () => {
      const handler = jest.fn();
      window.addEventListener('nunba:auth_changed', handler);
      try {
        const next = setGuestIdentity({
          user_id: 'guest-uuid-abc',
          token: 'hartos-guest-jwt',
          guest_name: 'Radiant.Green.lawliet',
        });
        expect(localStorage.getItem('access_token')).toBe('hartos-guest-jwt');
        expect(localStorage.getItem('guest_mode')).toBe('true');
        expect(localStorage.getItem('guest_user_id')).toBe('guest-uuid-abc');
        expect(localStorage.getItem('social_user_id')).toBe('guest-uuid-abc');
        expect(localStorage.getItem('hevolve_access_id')).toBe('guest-uuid-abc');
        expect(localStorage.getItem('guest_name')).toBe('Radiant.Green.lawliet');
        expect(localStorage.getItem('guest_name_verified')).toBe('true');
        expect(next.status).toBe('guest');
        expect(handler).toHaveBeenCalledTimes(1);
        expect(handler.mock.calls[0][0].detail.source).toBe('guest_register');
      } finally {
        window.removeEventListener('nunba:auth_changed', handler);
      }
    });

    test('throws when payload missing user_id', () => {
      expect(() => setGuestIdentity({})).toThrow(/user_id/);
      expect(() => setGuestIdentity({token: 'x'})).toThrow(/user_id/);
    });

    test('handles silent re-auth (no token, no guest_name) — still writes guest_user_id', () => {
      // Mirrors SocialContext.js:282-283 silent-recovery path.
      setGuestIdentity({user_id: 'recovery-id'});
      expect(localStorage.getItem('guest_mode')).toBe('true');
      expect(localStorage.getItem('guest_user_id')).toBe('recovery-id');
      expect(localStorage.getItem('access_token')).toBeNull();
      expect(localStorage.getItem('guest_name')).toBeNull();
    });
  });

  describe('clearAuth', () => {
    // An answer queued for a post that was never sent must not reach a
    // later test's post.
    afterEach(() => {
      axios.post.mockReset();
      axios.post.mockImplementation(
        () => Promise.resolve({status: 200, data: {}}));
    });

    test('atomically removes 12 auth keys, preserves HART node identity', async () => {
      // Seed every auth key
      localStorage.setItem('access_token', 'tok');
      localStorage.setItem('refresh_token', 'rtok');
      localStorage.setItem('expire_token', '3600');
      localStorage.setItem('user_id', encrypt('10202'));
      localStorage.setItem('email_address', encrypt('Sales@hertzai.com'));
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'g-1');
      localStorage.setItem('guest_name_verified', 'true');
      localStorage.setItem('social_user_id', 'g-1');
      localStorage.setItem('hevolve_access_id', 'g-1');
      localStorage.setItem('pending_cloud_user_id', '99');
      localStorage.setItem('pending_cloud_email', 'x@y');
      // HART identity — should SURVIVE logout
      localStorage.setItem('hart_sealed', 'true');
      localStorage.setItem('hart_name', 'Radiant.Green.lawliet');
      localStorage.setItem('hart_emoji', '🌿');
      localStorage.setItem('hart_language', 'en');
      localStorage.setItem('guest_name', 'Radiant.Green.lawliet');
      // Unrelated key — should SURVIVE
      localStorage.setItem('nunba_media_mode', 'audio');

      const handler = jest.fn();
      window.addEventListener('nunba:auth_changed', handler);
      try {
        const next = await clearAuth();
        // Auth keys cleared
        ['access_token', 'refresh_token', 'expire_token', 'user_id',
         'email_address', 'guest_mode', 'guest_user_id',
         'guest_name_verified', 'social_user_id', 'hevolve_access_id',
         'pending_cloud_user_id', 'pending_cloud_email'].forEach((k) => {
          expect(localStorage.getItem(k)).toBeNull();
        });
        // HART + unrelated preserved
        expect(localStorage.getItem('hart_sealed')).toBe('true');
        expect(localStorage.getItem('hart_name')).toBe('Radiant.Green.lawliet');
        expect(localStorage.getItem('hart_emoji')).toBe('🌿');
        expect(localStorage.getItem('hart_language')).toBe('en');
        expect(localStorage.getItem('guest_name')).toBe('Radiant.Green.lawliet');
        expect(localStorage.getItem('nunba_media_mode')).toBe('audio');
        expect(next.status).toBe('unauthenticated');
        expect(handler).toHaveBeenCalledTimes(1);
        expect(handler.mock.calls[0][0].detail.source).toBe('logout');
      } finally {
        window.removeEventListener('nunba:auth_changed', handler);
      }
    });

    // The desktop's sign-in record (user_data.json) decides who owns the
    // desktop, and the server refuses the page's 'guest' placeholder over a
    // real user.  Sign-out is the one place that clears it, with ''.
    test('clears the sign-in on the desktop record with the empty sentinel', async () => {
      const {chatApi} = require('../../services/socialApi');
      chatApi.post.mockClear();
      axios.post.mockClear();
      localStorage.setItem('access_token', 'tok');
      localStorage.setItem('user_id', encrypt('10202'));
      localStorage.setItem('email_address', encrypt('Sales@hertzai.com'));

      await clearAuth();

      // The one poster of the record: plain axios, 3 s bound.  Not the
      // shared client: its 401 handler and error banner do not belong here.
      expect(axios.post).toHaveBeenCalledTimes(1);
      expect(axios.post).toHaveBeenCalledWith(
        '/api/storage/set', {user_id: '', access_token: '', email: ''},
        {timeout: 3000});
      expect(chatApi.post).not.toHaveBeenCalled();
    });

    test('signs out in the page even when the desktop cannot be reached', async () => {
      axios.post.mockImplementationOnce(() => Promise.reject(new Error('down')));
      localStorage.setItem('access_token', 'tok');
      localStorage.setItem('user_id', encrypt('10202'));

      const next = await clearAuth();

      expect(next.status).toBe('unauthenticated');
      expect(localStorage.getItem('access_token')).toBeNull();
      expect(localStorage.getItem('user_id')).toBeNull();
    });

    // The login dialog's guest press waits for the record to be empty
    // before it writes the guest, so clearAuth resolves only then.
    test('the keys go at once; the promise resolves once the desktop has answered', async () => {
      let answer;
      axios.post.mockImplementationOnce(() => new Promise((r) => { answer = r; }));
      localStorage.setItem('access_token', 'tok');
      localStorage.setItem('user_id', encrypt('10202'));

      let settled = false;
      const pending = Promise.resolve(clearAuth())
        .then((s) => { settled = true; return s; });
      expect(localStorage.getItem('access_token')).toBeNull();
      expect(localStorage.getItem('user_id')).toBeNull();
      for (let i = 0; i < 5; i += 1) await Promise.resolve();
      expect(typeof answer).toBe('function');
      expect(settled).toBe(false);

      answer({status: 200, data: {}});
      const next = await pending;
      expect(settled).toBe(true);
      expect(next.status).toBe('unauthenticated');
    });
  });

  describe('applyHartSeal', () => {
    test('writes hart_* keys including optional tag, fires nunba:storage_hydrated', () => {
      const handler = jest.fn();
      window.addEventListener('nunba:storage_hydrated', handler);
      try {
        const next = applyHartSeal({
          name: 'Radiant.Green.lawliet',
          tag: 'sapphire',
          emoji: '🌿',
          language: 'en',
        });
        expect(localStorage.getItem('hart_sealed')).toBe('true');
        expect(localStorage.getItem('hart_name')).toBe('Radiant.Green.lawliet');
        expect(localStorage.getItem('hart_emoji')).toBe('🌿');
        expect(localStorage.getItem('hart_language')).toBe('en');
        expect(localStorage.getItem('hart_tag')).toBe('sapphire');
        // guest_name back-filled
        expect(localStorage.getItem('guest_name')).toBe('Radiant.Green.lawliet');
        // guest_mode auto-enabled
        expect(localStorage.getItem('guest_mode')).toBe('true');
        expect(next.hart.sealed).toBe(true);
        expect(next.hart.name).toBe('Radiant.Green.lawliet');
        expect(handler).toHaveBeenCalledTimes(1);
        expect(handler.mock.calls[0][0].detail.source).toBe('hart_seal');
      } finally {
        window.removeEventListener('nunba:storage_hydrated', handler);
      }
    });

    test('re-seal with name only — keeps prior emoji/language/tag intact', () => {
      // First seal: full payload
      applyHartSeal({
        name: 'OriginalName',
        tag: 'origTag',
        emoji: '🌿',
        language: 'en',
      });
      // Re-seal: name only (mirrors LightYourHART.js:1108 corrected-name path)
      applyHartSeal({name: 'CorrectedName'});

      expect(localStorage.getItem('hart_name')).toBe('CorrectedName');
      // Original values preserved (no clobber)
      expect(localStorage.getItem('hart_tag')).toBe('origTag');
      expect(localStorage.getItem('hart_emoji')).toBe('🌿');
      expect(localStorage.getItem('hart_language')).toBe('en');
      expect(localStorage.getItem('hart_sealed')).toBe('true');
    });

    test('does NOT overwrite guest_name if user already set one', () => {
      localStorage.setItem('guest_name', 'PreExistingName');
      applyHartSeal({name: 'NewHartName', language: 'en'});
      expect(localStorage.getItem('guest_name')).toBe('PreExistingName');
      expect(localStorage.getItem('hart_name')).toBe('NewHartName');
    });

    test('does NOT overwrite guest_mode if already set', () => {
      localStorage.setItem('guest_mode', 'true');
      applyHartSeal({name: 'Test'});
      expect(localStorage.getItem('guest_mode')).toBe('true');
    });

    test('null payload is a safe no-op', () => {
      const before = localStorage.length;
      applyHartSeal(null);
      expect(localStorage.length).toBe(before);
    });
  });

  describe('writer + hook integration — events propagate to subscribed component', () => {
    test('setAuthFromOtp triggers a hook re-render via nunba:auth_changed', async () => {
      const {result} = renderHook(() => useAuthSession());
      expect(result.current.status).toBe('unauthenticated');

      await act(async () => {
        await setAuthFromOtp({
          access_token: 'live-tok',
          user_id: 10202,
          email_address: 'Sales@hertzai.com',
        });
      });
      expect(result.current.status).toBe('cloud');
      expect(result.current.identity.user_id).toBe('10202');
      expect(result.current.identity.email).toBe('Sales@hertzai.com');
    });

    test('clearAuth triggers a hook re-render → unauthenticated', () => {
      localStorage.setItem('access_token', 'tok');
      localStorage.setItem('user_id', encrypt('10202'));
      localStorage.setItem('email_address', encrypt('s@h.com'));
      const {result} = renderHook(() => useAuthSession());
      expect(result.current.status).toBe('cloud');

      act(() => {
        clearAuth();
      });
      expect(result.current.status).toBe('unauthenticated');
    });
  });

  describe('setAccessToken — Phase 5 token refresh', () => {
    test('writes ONLY access_token, preserves all other keys, fires nunba:auth_changed source=token_refresh', () => {
      // Seed full session
      localStorage.setItem('access_token', 'old-token');
      localStorage.setItem('user_id', encrypt('10202'));
      localStorage.setItem('email_address', encrypt('s@h.com'));
      localStorage.setItem('refresh_token', encrypt('refresh-1'));
      localStorage.setItem('guest_user_id', 'g-1');
      localStorage.setItem('hart_sealed', 'true');
      localStorage.setItem('hart_name', 'TestName');

      const handler = jest.fn();
      window.addEventListener('nunba:auth_changed', handler);
      try {
        setAccessToken('new-token-xyz');
        expect(localStorage.getItem('access_token')).toBe('new-token-xyz');
        // Everything else preserved verbatim
        expect(localStorage.getItem('user_id')).toBe(encrypt('10202'));
        expect(localStorage.getItem('email_address')).toBe(encrypt('s@h.com'));
        expect(localStorage.getItem('refresh_token')).toBe(encrypt('refresh-1'));
        expect(localStorage.getItem('guest_user_id')).toBe('g-1');
        expect(localStorage.getItem('hart_sealed')).toBe('true');
        expect(localStorage.getItem('hart_name')).toBe('TestName');
        expect(handler).toHaveBeenCalledTimes(1);
        expect(handler.mock.calls[0][0].detail.source).toBe('token_refresh');
      } finally {
        window.removeEventListener('nunba:auth_changed', handler);
      }
    });

    test('null/empty token is safe no-op', () => {
      localStorage.setItem('access_token', 'existing');
      setAccessToken(null);
      setAccessToken('');
      setAccessToken(undefined);
      // No clobber
      expect(localStorage.getItem('access_token')).toBe('existing');
    });
  });

  describe('clearAccessTokenForExpiry — Phase 5 401 invalidation', () => {
    test('removes ONLY access_token, preserves recovery keys, fires legacy auth:expired event', () => {
      // Seed: cloud + guest co-existing (the 4-layer pattern)
      localStorage.setItem('access_token', 'expired-tok');
      localStorage.setItem('refresh_token', encrypt('refresh-xyz'));
      localStorage.setItem('user_id', encrypt('10202'));
      localStorage.setItem('guest_user_id', 'g-1');
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_name', 'GuestName');
      localStorage.setItem('hart_sealed', 'true');

      const handler = jest.fn();
      window.addEventListener('auth:expired', handler);
      try {
        clearAccessTokenForExpiry();
        // access_token gone
        expect(localStorage.getItem('access_token')).toBeNull();
        // EVERYTHING else preserved — silent recovery depends on these
        expect(localStorage.getItem('refresh_token')).toBe(encrypt('refresh-xyz'));
        expect(localStorage.getItem('user_id')).toBe(encrypt('10202'));
        expect(localStorage.getItem('guest_user_id')).toBe('g-1');
        expect(localStorage.getItem('guest_mode')).toBe('true');
        expect(localStorage.getItem('guest_name')).toBe('GuestName');
        expect(localStorage.getItem('hart_sealed')).toBe('true');
        // Legacy event fires (NOT nunba:auth_changed — SocialContext
        // silent-recovery listener at line 272 keys off 'auth:expired')
        expect(handler).toHaveBeenCalledTimes(1);
        // ...naming the refused login, so useStorageSync can tell the
        // desktop's own login apart from it (13 Dec).
        expect(handler.mock.calls[0][0].detail).toEqual({token: 'expired-tok'});
      } finally {
        window.removeEventListener('auth:expired', handler);
      }
    });

    test('also fires nunba:auth_changed? — NO, only auth:expired (silent-recovery contract)', () => {
      const expiredHandler = jest.fn();
      const changedHandler = jest.fn();
      window.addEventListener('auth:expired', expiredHandler);
      window.addEventListener('nunba:auth_changed', changedHandler);
      try {
        localStorage.setItem('access_token', 'tok');
        clearAccessTokenForExpiry();
        expect(expiredHandler).toHaveBeenCalledTimes(1);
        // Critical: nunba:auth_changed NOT fired.  If it were, the
        // useAuthSession hook would short-circuit silent recovery
        // by re-reading the session BEFORE the SocialContext
        // auth:expired handler had a chance to call guestRecover.
        expect(changedHandler).not.toHaveBeenCalled();
      } finally {
        window.removeEventListener('auth:expired', expiredHandler);
        window.removeEventListener('nunba:auth_changed', changedHandler);
      }
    });
  });
});

describe('the sign-in phone the checkout needs', () => {
  const {
    readSessionPhone,
    setSessionPhone,
  } = require('../../hooks/useAuthSession');

  beforeEach(() => localStorage.clear());

  test('setAuthFromOtp keeps the phone encrypted, and readSessionPhone gives it back', async () => {
    await setAuthFromOtp({
      access_token: 'kong-bearer-xyz',
      user_id: 10202,
      phone_number: '9000000001',
    });
    expect(localStorage.getItem('phone_number')).toBe(encrypt('9000000001'));
    expect(readSessionPhone()).toBe('9000000001');
  });

  test('a sign-in whose response has no phone removes one left by an earlier account', async () => {
    localStorage.setItem('phone_number', encrypt('9000000099'));
    await setAuthFromOtp({access_token: 'kong-bearer-xyz', user_id: 10202});
    expect(localStorage.getItem('phone_number')).toBeNull();
    expect(readSessionPhone()).toBeNull();
  });

  test('clearAuth removes the phone with the rest of the sign-in', async () => {
    await setAuthFromOtp({access_token: 'kong-bearer-xyz', user_id: 10202});
    // Seeded directly, so this fails on a clearAuth that forgets the phone key.
    localStorage.setItem('phone_number', encrypt('9000000001'));
    clearAuth();
    expect(localStorage.getItem('phone_number')).toBeNull();
  });

  test.each([[undefined], [null], [''], ['   ']])(
    'setSessionPhone(%j) stores nothing',
    (phone) => {
      localStorage.setItem('phone_number', encrypt('9000000099'));
      setSessionPhone(phone);
      expect(localStorage.getItem('phone_number')).toBeNull();
    }
  );

  test('a phone that does not decrypt reads as none', () => {
    localStorage.setItem('phone_number', 'not-ciphertext');
    expect(readSessionPhone()).toBeNull();
  });
});

