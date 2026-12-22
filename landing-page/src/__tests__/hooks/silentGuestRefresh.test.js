/**
 * silentGuestRefresh.test.js — #209 canonical guest-refresh helper.
 *
 * Verifies the consolidated silent-recover path that replaces the
 * three open-coded sites at Demopage.js:262 (auto-refresh useEffect),
 * Demopage.js:3725 (401 mid-chat helper), and SocialContext.js:261/309
 * (auth:expired listener).
 */

jest.mock('../../utils/encryption', () => ({
  __esModule: true,
  encrypt: (v) => (v == null ? null : `ENC:${String(v)}`),
  decrypt: (v) => {
    if (!v || typeof v !== 'string') return null;
    if (!v.startsWith('ENC:')) return null;
    return v.slice(4);
  },
}));

const mockGuestRegister = jest.fn();
jest.mock('../../services/socialApi', () => ({
  __esModule: true,
  authApi: {
    guestRegister: (...args) => mockGuestRegister(...args),
  },
}));

const mockGetStableDeviceId = jest.fn();
jest.mock('../../utils/deviceId', () => ({
  __esModule: true,
  getStableDeviceId: (...args) => mockGetStableDeviceId(...args),
}));

const {silentGuestRefresh} = require('../../hooks/useAuthSession');

beforeEach(() => {
  localStorage.clear();
  mockGuestRegister.mockReset();
  mockGetStableDeviceId.mockReset();
  mockGetStableDeviceId.mockResolvedValue('dev-fingerprint-abc');
});

describe('silentGuestRefresh', () => {
  test('returns null when guest_name missing (not in guest mode)', async () => {
    const result = await silentGuestRefresh();
    expect(result).toBeNull();
    expect(mockGuestRegister).not.toHaveBeenCalled();
  });

  test('calls guest-register with guest_name + device_id, returns token', async () => {
    localStorage.setItem('guest_name', 'Radiant.Green.lawliet');
    mockGuestRegister.mockResolvedValue({
      data: {
        user: {id: 'u-42'},
        token: 'jwt-new',
        existing: true,
      },
    });

    const result = await silentGuestRefresh();

    expect(mockGetStableDeviceId).toHaveBeenCalledTimes(1);
    expect(mockGuestRegister).toHaveBeenCalledWith({
      guest_name: 'Radiant.Green.lawliet',
      device_id: 'dev-fingerprint-abc',
    });
    expect(result).toEqual({
      token: 'jwt-new',
      user_id: 'u-42',
      existing: true,
    });

    // Canonical writer wrote to localStorage via setGuestIdentity
    expect(localStorage.getItem('access_token')).toBe('jwt-new');
    expect(localStorage.getItem('guest_mode')).toBe('true');
    expect(localStorage.getItem('guest_user_id')).toBe('u-42');
    expect(localStorage.getItem('social_user_id')).toBe('u-42');
  });

  // 2026-10-21: the HART ceremony seals BEFORE guest_name exists in
  // localStorage (applyHartSeal back-fills it afterwards), so a first-run
  // guest had no account when /api/hart/seal was called and the seal
  // answered 400 "No user_id".  The ceremony now registers the guest
  // under the name being sealed, through this helper.
  test('registers under an explicit guestName before guest_name is stored', async () => {
    expect(localStorage.getItem('guest_name')).toBeNull();
    mockGuestRegister.mockResolvedValue({
      data: {user: {id: 'u-first'}, token: 'jwt-first', existing: false},
    });

    const result = await silentGuestRefresh({guestName: 'kazera'});

    expect(mockGuestRegister).toHaveBeenCalledWith({
      guest_name: 'kazera',
      device_id: 'dev-fingerprint-abc',
    });
    expect(result).toEqual({token: 'jwt-first', user_id: 'u-first', existing: false});
    expect(localStorage.getItem('access_token')).toBe('jwt-first');
    expect(localStorage.getItem('guest_name')).toBe('kazera');
  });

  test('an explicit guestName wins over the stored one', async () => {
    localStorage.setItem('guest_name', 'Old.Name');
    mockGuestRegister.mockResolvedValue({
      data: {user: {id: 'u-2'}, token: 'jwt-2', existing: true},
    });
    await silentGuestRefresh({guestName: 'newname'});
    expect(mockGuestRegister.mock.calls[0][0].guest_name).toBe('newname');
  });

  test('returns null when backend omits token', async () => {
    localStorage.setItem('guest_name', 'Sky.Walker');
    mockGuestRegister.mockResolvedValue({data: {user: {id: 'u-1'}}});
    const result = await silentGuestRefresh();
    expect(result).toBeNull();
    // access_token NOT written
    expect(localStorage.getItem('access_token')).toBeNull();
  });

  test('returns null and does not throw on network failure', async () => {
    localStorage.setItem('guest_name', 'Sky.Walker');
    mockGuestRegister.mockRejectedValue(new Error('ECONNREFUSED'));
    const result = await silentGuestRefresh();
    expect(result).toBeNull();
  });

  test('tolerates getStableDeviceId failure (passes undefined device_id)', async () => {
    localStorage.setItem('guest_name', 'Sky.Walker');
    mockGetStableDeviceId.mockRejectedValue(new Error('fp blocked'));
    mockGuestRegister.mockResolvedValue({
      data: {user: {id: 'u-9'}, token: 'jwt-9', existing: false},
    });
    const result = await silentGuestRefresh();
    expect(mockGuestRegister).toHaveBeenCalledWith({
      guest_name: 'Sky.Walker',
      device_id: undefined,
    });
    expect(result).toEqual({token: 'jwt-9', user_id: 'u-9', existing: false});
  });

  // 2026-11-24: every silent path (SocialContext's expired-token mount,
  // guest restore and 401 handler; Demopage's mount auto-refresh, which
  // calls this with no arguments) minted a guest over a signed-in account's
  // keys whenever guest_mode and a guest name were set.  None may now.
  describe('never mints over a cloud account', () => {
    const seedAccountAfter401 = () => {
      localStorage.setItem('user_id', 'ENC:10202');
      localStorage.setItem('email_address', 'ENC:sales@hertzai.com');
      localStorage.setItem('phone_number', 'ENC:+919000000001');
      localStorage.setItem('refresh_token', 'ENC:refresh-1');
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', 'hw-guest-1');
      localStorage.setItem('guest_name', 'Radiant.Green.buildra');
    };

    beforeEach(() => {
      mockGuestRegister.mockResolvedValue({
        data: {user: {id: 'g-minted'}, token: 'guest-jwt-minted', existing: true},
      });
    });

    test('a cloud user_id left by a 401: null, no guest-register, every cloud key kept', async () => {
      seedAccountAfter401();
      const result = await silentGuestRefresh();
      expect(result).toBeNull();
      expect(mockGuestRegister).not.toHaveBeenCalled();
      expect(localStorage.getItem('access_token')).toBeNull();
      expect(localStorage.getItem('user_id')).toBe('ENC:10202');
      expect(localStorage.getItem('email_address')).toBe('ENC:sales@hertzai.com');
      expect(localStorage.getItem('phone_number')).toBe('ENC:+919000000001');
      expect(localStorage.getItem('refresh_token')).toBe('ENC:refresh-1');
      expect(localStorage.getItem('guest_user_id')).toBe('hw-guest-1');
    });

    test("useStorageSync's pending state (pending_cloud_user_id): null, no guest-register", async () => {
      localStorage.setItem('pending_cloud_user_id', '10202');
      localStorage.setItem('pending_cloud_email', 'sales@hertzai.com');
      localStorage.setItem('guest_mode', 'true');
      localStorage.setItem('guest_user_id', '10202');
      localStorage.setItem('guest_name', 'Radiant.Green.buildra');
      expect(await silentGuestRefresh()).toBeNull();
      expect(mockGuestRegister).not.toHaveBeenCalled();
      expect(localStorage.getItem('pending_cloud_user_id')).toBe('10202');
    });

    test('a token still stored: null, no guest-register, the token kept', async () => {
      localStorage.setItem('access_token', 'kong-tok');
      localStorage.setItem('guest_name', 'Radiant.Green.buildra');
      expect(await silentGuestRefresh()).toBeNull();
      expect(mockGuestRegister).not.toHaveBeenCalled();
      expect(localStorage.getItem('access_token')).toBe('kong-tok');
    });

    test('the HART ceremony name does not get past it either', async () => {
      seedAccountAfter401();
      expect(await silentGuestRefresh({guestName: 'kazera'})).toBeNull();
      expect(mockGuestRegister).not.toHaveBeenCalled();
    });
  });

  test('fires nunba:auth_changed via setGuestIdentity', async () => {
    localStorage.setItem('guest_name', 'Test.Guest');
    mockGuestRegister.mockResolvedValue({
      data: {user: {id: 'u-77'}, token: 'jwt-77', existing: true},
    });
    const handler = jest.fn();
    window.addEventListener('nunba:auth_changed', handler);
    try {
      await silentGuestRefresh();
      expect(handler).toHaveBeenCalledTimes(1);
      expect(handler.mock.calls[0][0].detail.source).toBe('guest_register');
    } finally {
      window.removeEventListener('nunba:auth_changed', handler);
    }
  });
});


test('a pending guest refresh cannot overwrite completed email login', async () => {
  localStorage.setItem('guest_name', 'Old.Guest');
  let complete;
  let started;
  const requestStarted = new Promise(resolve => { started = resolve; });
  mockGuestRegister.mockImplementation(() => new Promise(resolve => { complete = resolve; started(); }));
  const refresh = silentGuestRefresh();
  await requestStarted;
  // setAuthFromOtp binds the sign-in on the desktop before it writes the
  // token (main 82e62c0e): the login is complete once it resolves.
  await require('../../hooks/useAuthSession').setAuthFromOtp({access_token: 'email-token', user_id: 'email-user', email_address: 'test@example.invalid'});
  complete({data: {user: {id: 'guest-old'}, token: 'old-guest-token'}});
  expect(await refresh).toBeNull();
  expect(localStorage.getItem('access_token')).toBe('email-token');
  expect(localStorage.getItem('guest_mode')).toBeNull();
});

test('a pending guest refresh cannot overwrite a token the window took meanwhile', async () => {
  // restoreDesktopLogin writes only access_token; guest_name stays as it was.
  localStorage.setItem('guest_name', 'Old.Guest');
  let complete;
  let started;
  const requestStarted = new Promise(resolve => { started = resolve; });
  mockGuestRegister.mockImplementation(() => new Promise(resolve => { complete = resolve; started(); }));
  const refresh = silentGuestRefresh();
  await requestStarted;
  localStorage.setItem('access_token', 'desktop-token');
  complete({data: {user: {id: 'guest-old'}, token: 'old-guest-token'}});
  expect(await refresh).toBeNull();
  expect(localStorage.getItem('access_token')).toBe('desktop-token');
  expect(localStorage.getItem('guest_user_id')).toBeNull();
});
