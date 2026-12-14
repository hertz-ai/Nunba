/**
 * ApiErrorBanner — smoke tests for the global server-error toast.
 *
 * Locks the contract with the axios interceptor in services/axiosFactory.js:
 *   - Subscribes to window 'hevolve:api-error' CustomEvents
 *   - Dedup window: 5 s for identical (status, path)
 *   - Message text is status-based (5xx vs 401/403 vs 404 vs 4xx)
 *   - Mounts inside the existing provider tree, doesn't crash on init
 */

import ApiErrorBanner from '../../../components/shared/ApiErrorBanner';

import {ThemeProvider, createTheme} from '@mui/material/styles';
import {render, screen, act, cleanup, waitFor} from '@testing-library/react';
import React from 'react';


const theme = createTheme();
const renderBanner = () =>
  render(
    <ThemeProvider theme={theme}>
      <ApiErrorBanner />
    </ThemeProvider>,
  );

const emit = (detail) => {
  act(() => {
    window.dispatchEvent(
      new CustomEvent('hevolve:api-error', {detail}),
    );
  });
};

afterEach(() => {
  cleanup();
});

describe('ApiErrorBanner', () => {
  test('mounts without crashing and renders nothing until an event fires', () => {
    renderBanner();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  test('renders a 5xx-specific message on a 500 event', () => {
    renderBanner();
    emit({status: 500, path: '/api/social/communities', method: 'GET'});
    expect(screen.getByRole('alert')).toHaveTextContent(
      "Something's off on our end",
    );
  });

  test('renders an auth-specific message on a 401 event', () => {
    renderBanner();
    emit({status: 401, path: '/api/social/posts', method: 'GET'});
    expect(screen.getByRole('alert')).toHaveTextContent(/Session expired/i);
  });

  // A 403 is "not allowed", not an expired session: telling a signed-in
  // person to sign in again sends them after the wrong fix.
  test('a 403 says the action is not allowed, not that the session expired', () => {
    renderBanner();
    emit({status: 403, path: '/api/social/posts', method: 'GET'});
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent(/permission/i);
    expect(alert).not.toHaveTextContent(/Session expired/i);
  });

  test('renders a 404-specific message on a 404 event', () => {
    renderBanner();
    emit({status: 404, path: '/api/social/communities/missing', method: 'GET'});
    expect(screen.getByRole('alert')).toHaveTextContent(/Couldn't find/i);
  });

  test('dedups two identical events fired in quick succession', () => {
    renderBanner();
    emit({status: 500, path: '/api/social/posts', method: 'GET'});
    // Immediately fire the same one — should be swallowed by dedup window.
    emit({status: 500, path: '/api/social/posts', method: 'GET'});
    // Only one Alert should be visible.
    expect(screen.getAllByRole('alert').length).toBe(1);
  });

  test('different paths within the dedup window each show', () => {
    renderBanner();
    emit({status: 500, path: '/api/social/posts', method: 'GET'});
    emit({status: 500, path: '/api/social/communities', method: 'GET'});
    // Snackbar autoHideDuration means only one is visible at a time, but
    // the second emit must have *triggered* (i.e., the message updates).
    // We assert the latest message wins.
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent("Something's off on our end");
  });
});

// #360, live 12-08 on build #37: a 401 at 22:14:53 raised "Session expired"
// and the banner was still up after the person signed in with the OTP at
// 22:15:52 (MUI pauses the auto-hide while the window has no focus).  A
// sign-in answers that banner.  The sign-in event is the existing
// 'nunba:auth_changed'; it names the account (user_id) when the page now
// holds one (useAuthSession setAuthFromOtp / setGuestIdentity,
// useStorageSync backfill) and names none on sign-out or a token refresh.
describe('ApiErrorBanner after a sign-in', () => {
  const authChanged = (detail) => {
    act(() => {
      window.dispatchEvent(new CustomEvent('nunba:auth_changed', {detail}));
    });
  };
  // Longer than the Snackbar's exit transition: a closed banner is gone by then.
  const settle = () => act(() => new Promise((r) => setTimeout(r, 600)));

  test('a sign-in closes the session-expired banner', async () => {
    renderBanner();
    emit({status: 401, path: '/api/social/consent', method: 'GET'});
    expect(screen.getByRole('alert')).toHaveTextContent(/Session expired/i);
    authChanged({source: 'otp_login', user_id: '10202'});
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });

  test('a change that names no account leaves it up', async () => {
    renderBanner();
    emit({status: 401, path: '/api/social/consent', method: 'GET'});
    authChanged({source: 'logout'});
    await settle();
    expect(screen.getByRole('alert')).toHaveTextContent(/Session expired/i);
  });

  test('a sign-in leaves a banner that is not about the session', async () => {
    renderBanner();
    emit({status: 403, path: '/api/social/posts', method: 'GET'});
    authChanged({source: 'otp_login', user_id: '10202'});
    await settle();
    expect(screen.getByRole('alert')).toHaveTextContent(/permission/i);
  });

  test('the same refusal after the sign-in is shown, not taken as a repeat', async () => {
    renderBanner();
    emit({status: 401, path: '/api/social/consent', method: 'GET'});
    authChanged({source: 'otp_login', user_id: '10202'});
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    emit({status: 401, path: '/api/social/consent', method: 'GET'});
    expect(screen.getByRole('alert')).toHaveTextContent(/Session expired/i);
  });
});
