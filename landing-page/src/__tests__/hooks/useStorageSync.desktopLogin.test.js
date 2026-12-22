/**
 * A stray guest token outside guest mode takes the desktop's cloud login
 * through useStorageSync's own hydrate (strayGuestToken counts it as no
 * session), not a separate adopt path.
 *
 * Own file: the cloud keyset is AES-encrypted with ENCRYPTION_KEY, which
 * jest has none of (encrypt returns null, and useStorageSync.test.js relies
 * on that), so this file stands in a reversible encrypt/decrypt to check
 * that readAuthSession really resolves the window to 'cloud'.
 */
import {renderHook, waitFor} from '@testing-library/react';

jest.mock('axios', () => ({
  __esModule: true,
  default: {get: jest.fn(), post: jest.fn()},
}));
jest.mock('../../utils/encryption', () => ({
  encrypt: (v) => (v == null ? null : `enc:${v}`),
  decrypt: (v) => (v && v.startsWith('enc:') ? v.slice(4) : null),
}));

const axios = require('axios').default;
const useStorageSync = require('../../hooks/useStorageSync').default;

const GUEST_JWT = 'h.' + btoa(JSON.stringify({username: 'guest_10202'})) + '.s';

function mockStorageReturning(values) {
  axios.get.mockImplementation((url) => {
    const key = url.split('/').pop();
    return Promise.resolve({data: {data: values[key] ?? null, success: true}});
  });
}

beforeEach(() => {
  jest.clearAllMocks();
  localStorage.clear();
});

// Live 2026-12-18: the packaged app's own WebKit store held a guest token
// from its first launch but neither guest_mode nor the cloud user_id, so
// the window said "Please login to talk to agent." while user_data.json
// held the desktop's cloud sign-in.  The window takes the desktop's login;
// a real guest session, or a desktop without a cloud login, is left alone.
describe('a stray guest token outside guest mode takes the desktop login', () => {
  const {readAuthSession} = require('../../hooks/useAuthSession');
  const DESKTOP = {access_token: 'desktop-cloud-token', user_id: '17350',
    email: 'owner@example.com', hart_sealed: 'true'};

  function strayGuestWindow() {
    localStorage.setItem('access_token', GUEST_JWT);
    localStorage.setItem('guest_user_id', 'g_hw');
    localStorage.setItem('hart_sealed', 'true');
  }

  it('adopts the cloud login on file and the window resolves to cloud', async () => {
    strayGuestWindow();
    mockStorageReturning(DESKTOP);
    const seen = [];
    const onHydrated = (e) => seen.push(e.detail);
    window.addEventListener('nunba:storage_hydrated', onHydrated);

    expect(readAuthSession().status).toBe('unauthenticated');
    renderHook(() => useStorageSync());

    await waitFor(() => {
      expect(localStorage.getItem('access_token')).toBe('desktop-cloud-token');
    });
    window.removeEventListener('nunba:storage_hydrated', onHydrated);
    const session = readAuthSession();
    expect(session.status).toBe('cloud');
    expect(session.identity.user_id).toBe('17350');
    expect(session.identity.email).toBe('owner@example.com');
    expect(localStorage.getItem('guest_user_id')).toBeNull();
    // The hydrate's own signal (useAuthSession re-reads on it).
    await waitFor(() => expect(seen.length).toBe(1));
    expect(seen[0].hydrated_keys).toEqual(
        expect.arrayContaining(['access_token', 'user_id', 'email']));
    // The desktop login was read once, by the hydrate: no second fetch path.
    const tokenReads = axios.get.mock.calls
        .filter(([url]) => url.endsWith('/access_token'));
    expect(tokenReads).toHaveLength(1);
  });

  it('leaves a window in guest mode alone', async () => {
    strayGuestWindow();
    localStorage.setItem('guest_mode', 'true');
    mockStorageReturning(DESKTOP);

    renderHook(() => useStorageSync());
    await new Promise((r) => setTimeout(r, 50));

    expect(localStorage.getItem('access_token')).toBe(GUEST_JWT);
    expect(localStorage.getItem('guest_user_id')).toBe('g_hw');
    expect(readAuthSession().status).toBe('guest');
  });

  it('leaves the window alone when the desktop holds only a guest login', async () => {
    strayGuestWindow();
    mockStorageReturning({...DESKTOP, access_token: GUEST_JWT});

    renderHook(() => useStorageSync());
    await new Promise((r) => setTimeout(r, 50));

    expect(localStorage.getItem('access_token')).toBe(GUEST_JWT);
    expect(localStorage.getItem('user_id')).toBeNull();
  });

  it('leaves the window alone when the desktop has no account on file', async () => {
    strayGuestWindow();
    mockStorageReturning({access_token: 'desktop-cloud-token'});

    renderHook(() => useStorageSync());
    await new Promise((r) => setTimeout(r, 50));

    expect(localStorage.getItem('access_token')).toBe(GUEST_JWT);
    expect(localStorage.getItem('user_id')).toBeNull();
  });
});
