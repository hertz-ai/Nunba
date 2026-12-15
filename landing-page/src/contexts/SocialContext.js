import useAuthSession, {
  clearAuth,
  readAuthSession,
  setGuestIdentity,
  setAccessToken,
  silentGuestRefresh,
} from '../hooks/useAuthSession';
import {restoreDesktopLogin} from '../hooks/useStorageSync';
import {useReferral} from '../hooks/useReferral';
import {apiCache} from '../services/apiCache';
import realtimeService from '../services/realtimeService';
import {
  authApi,
  notificationsApi,
  resonanceApi,
  onboardingApi,
  mailerApi,
} from '../services/socialApi';

import React, {
  createContext,
  useContext,
  useState,
  useEffect,
  useCallback,
  useMemo,
  useRef,
} from 'react';

const SocialContext = createContext();

/**
 * Recover `guest_user_id` from the Flask-injected hardware-derived
 * id when localStorage was wiped (WebView2 UserDataFolder wipe on
 * uninstall/reinstall).  Runs at module load so every subsequent
 * localStorage.getItem('guest_user_id') call sees the restored id.
 *
 * Idempotent: if localStorage already has a guest_user_id, we leave
 * it alone.  The stability invariant ("same hardware → same id")
 * guarantees the injected id == the one that was wiped.
 *
 * See desktop/guest_identity.py for the derivation contract and
 * J201/J206/J207 for behavioural guards.
 */
(function _restoreGuestIdFromInjection() {
  try {
    if (typeof window === 'undefined' || typeof localStorage === 'undefined') {
      return;
    }
    const existing = localStorage.getItem('guest_user_id');
    if (existing) return;
    const injected = window.__NUNBA_GUEST_ID__;
    if (injected && typeof injected === 'string') {
      localStorage.setItem('guest_user_id', injected);
    }
  } catch {
    /* quota / access — best effort */
  }
})();

export function SocialProvider({children}) {
  // Capture referral code from URL on mount
  useReferral();
  // Phase 3c of auth consolidation: render-time isGuest derivation
  // now reads from canonical session.  Writer paths (guestRecover /
  // guestRegister setItem blocks) stay on direct localStorage calls
  // and move in Phase 4.
  const _authSession = useAuthSession();

  const [currentUser, setCurrentUser] = useState(null);
  const [resonance, setResonance] = useState(null);
  const [onboardingProgress, setOnboardingProgress] = useState(null);
  const [currentSeason, setCurrentSeason] = useState(null);
  const [unreadCount, setUnreadCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [authError, setAuthError] = useState(null);
  // What /auth/me said about the stored token: 'answered' (200, 401, 403),
  // 'unanswered' (anything else), 'asking', or 'none' (never asked).
  // 'unanswered' is not signed out: on 2026-10-19 the desktop page asked
  // ~10 s before HARTOS registered the route, got 404, and was sent from
  // Admin to /social for the rest of its life.  Guards ask again
  // (RoleGuard.useAccessCheck).
  const [profileAnswer, setProfileAnswer] = useState('none');

  const fetchProfile = useCallback(async () => {
    setProfileAnswer('asking');
    try {
      setAuthError(null);
      const res = await authApi.me();
      setCurrentUser(res.data);
      setProfileAnswer('answered');
    } catch (err) {
      const status = err?.response?.status || err?.status;
      if (status === 401 || status === 403) {
        // Token is invalid/expired — clear user
        setCurrentUser(null);
        setProfileAnswer('answered');
      } else {
        // No answer about the token (backend unreachable, route not there
        // yet, server error) — keep JWT-based user as fallback
        setAuthError('Unable to connect to server');
        setCurrentUser((prev) => prev); // keep existing JWT-decoded user if any
        setProfileAnswer('unanswered');
      }
    } finally {
      setLoading(false);
    }
  }, []);

  const fetchResonance = useCallback(async () => {
    try {
      const res = await resonanceApi.getWallet();
      setResonance(res.data);
    } catch {
      // silent
    }
  }, []);

  const fetchOnboarding = useCallback(async () => {
    try {
      const res = await onboardingApi.getProgress();
      setOnboardingProgress(res.data);
    } catch {
      // silent
    }
  }, []);

  const fetchUnread = useCallback(async () => {
    try {
      // silentError [404]: fired at mount beside /auth/me, often before
      // HARTOS has registered /notifications; the count just stays 0 and the
      // 30 s poll asks again, so the banner has nothing to report.
      const res = await notificationsApi.list({unread: true, limit: 1},
        {silentError: [404]});
      setUnreadCount(res.meta ? res.meta.total : 0);
    } catch {
      // silent
    }
  }, []);

  useEffect(() => {
    const token = localStorage.getItem('access_token');
    if (token) {
      // Decode JWT payload for instant UI (no signature check — just for display).
      // This becomes the fallback user if backend is unreachable.
      try {
        const payload = JSON.parse(atob(token.split('.')[1]));
        if (payload.exp && payload.exp * 1000 < Date.now()) {
          // Token expired — clear it
          localStorage.removeItem('access_token');
          // If this was a guest session, try to silently recover it
          // instead of losing the entire session.  Canonical helper —
          // #209 — uses guest-register's idempotent device_id path
          // (the right API for silent JWT refresh).  Previously called
          // guestRecover with device_id+display_name which is the wrong
          // payload (recovery requires the 6-word code) and silently
          // failed in .catch().
          const guestId = localStorage.getItem('guest_user_id');
          const guestName = localStorage.getItem('guest_name');
          if (localStorage.getItem('guest_mode') === 'true' && guestId) {
            silentGuestRefresh()
              .then((result) => {
                if (result) {
                  setCurrentUser({
                    id: result.user_id,
                    username: guestName || 'User',
                    role: 'guest',
                  });
                  fetchProfile();
                } else if (readAuthSession().status === 'guest') {
                  setCurrentUser({ id: guestId, username: guestName || 'User', role: 'guest' });
                } else {
                  // A cloud account's keys are here: it signs in again,
                  // the page does not become the guest.
                  setCurrentUser(null);
                }
              })
              .finally(() => setLoading(false));
            return;
          }
          setLoading(false);
          return;
        }
        setCurrentUser({
          id: payload.user_id || localStorage.getItem('social_user_id'),
          username:
            payload.username || localStorage.getItem('guest_name') || 'User',
          role: payload.role || 'flat',
          _fromJwt: true, // flag: populated from JWT, not backend
        });
      } catch {
        // Not a valid JWT — fall through to fetchProfile
      }
      fetchProfile();
      fetchResonance();
      fetchOnboarding();
      fetchUnread();
      // Poll unread as fallback (SSE provides instant updates when available)
      const interval = setInterval(fetchUnread, 30000);
      // Proactive JWT refresh — check every 60s, refresh 5 min before expiry
      let _refreshing = false;
      const tokenRefreshInterval = setInterval(() => {
        if (_refreshing) return; // prevent concurrent refresh requests
        try {
          const t = localStorage.getItem('access_token');
          if (!t) return;
          const p = JSON.parse(atob(t.split('.')[1]));
          if (p.exp) {
            const expiresIn = p.exp * 1000 - Date.now();
            if (expiresIn > 0 && expiresIn < 5 * 60 * 1000) {
              const refreshToken = localStorage.getItem('refresh_token');
              if (refreshToken) {
                _refreshing = true;
                mailerApi
                  .renewToken({refresh_token: refreshToken})
                  .then((res) => {
                    // Phase 5 — canonical token refresh.  Same effect
                    // as prior `localStorage.setItem('access_token',
                    // res.access_token)` PLUS dispatches
                    // nunba:auth_changed so subscribers see the
                    // rotated token without waiting for the 1s poll.
                    if (res?.access_token) setAccessToken(res.access_token);
                  })
                  .catch(() => {}) // silent — worst case 401 interceptor handles it
                  .finally(() => {
                    _refreshing = false;
                  });
              }
            }
          }
        } catch {
          // Invalid token format — ignore
        }
      }, 60_000);
      // Subscribe to realtime events for instant updates
      const unsubNotification = realtimeService.on('notification', () => {
        setUnreadCount((c) => c + 1);
      });
      const unsubAchievement = realtimeService.on('achievement', () => {
        fetchResonance();
      });
      return () => {
        clearInterval(interval);
        clearInterval(tokenRefreshInterval);
        unsubNotification();
        unsubAchievement();
      };
    } else if (localStorage.getItem('guest_mode') === 'true') {
      // No token but guest session exists — restore from localStorage.
      // The user's chosen name and identity persist independently of JWT.
      const guestId = localStorage.getItem('guest_user_id');
      const guestName = localStorage.getItem('guest_name');
      if (guestId || guestName) {
        // Shown as the guest only when the session itself is a guest; an
        // account that must sign in again ('pending') is not shown as one
        // (silentGuestRefresh refuses to mint over it too).
        setCurrentUser(readAuthSession().status === 'guest' ? {
          id: guestId || `guest-${Date.now()}`,
          username: guestName || 'User',
          role: 'guest',
        } : null);
        // Try to silently re-authenticate in the background.  #209 —
        // canonical helper uses guest-register's idempotent device_id
        // path (the correct API; guestRecover requires the 6-word code).
        silentGuestRefresh().catch(() => {});
      }
      setLoading(false);
    } else {
      setLoading(false);
    }
    // A change of signed-in account is followed by the #254 effect below.
  }, [fetchProfile, fetchResonance, fetchOnboarding, fetchUnread]);

  // #254: the profile above is asked once, when the app opens, so a sign-in
  // or a second sign-in on the chat page (no reload) left the Feed naming the
  // account of that moment while the chat named the new one (owner 10 Dec).
  // When the session's signed-in cloud account changes, ask again: the
  // profile and what belongs to it (resonance, onboarding, unread count),
  // as the setup above does at open.  A guest's own refresh is not an
  // account change and reloads nothing (#50).
  const _cloudAccount = _authSession.status === 'cloud'
    ? String(_authSession.identity.user_id) : '';
  const _profileAskedFor = useRef(_cloudAccount);
  useEffect(() => {
    if (_profileAskedFor.current === _cloudAccount) return;
    _profileAskedFor.current = _cloudAccount; // '' after a sign-out
    if (_cloudAccount) {
      fetchProfile();
      fetchResonance();
      fetchOnboarding();
      fetchUnread();
    }
  }, [_cloudAccount, fetchProfile, fetchResonance, fetchOnboarding, fetchUnread]);

  const logout = useCallback(() => {
    clearAuth(); // the one logout: every auth key, plus the desktop's copy
    apiCache.clearAll(); // Flush user-scoped cache to prevent data bleed
    setCurrentUser(null);
    setResonance(null);
    setOnboardingProgress(null);
    setUnreadCount(0);
  }, []);

  // Listen for token expiry events dispatched by socialApi 401 interceptor
  useEffect(() => {
    const handleExpiry = (ev) => {
      // For guests, preserve identity — only clear the token, not the session.
      // The user's name and local mind persist regardless of JWT state.
      // Not when a cloud account's keys are here: guest_mode and a guest id
      // sit beside an account too.  That page is signed out below, and the
      // account signs in again.
      if (localStorage.getItem('guest_mode') === 'true'
          && readAuthSession().status === 'guest') {
        const guestId = localStorage.getItem('guest_user_id');
        const guestName = localStorage.getItem('guest_name');
        if (guestId || guestName) {
          setCurrentUser({
            id: guestId || `guest-${Date.now()}`,
            username: guestName || 'User',
            role: 'guest',
          });
          // #209 — canonical silent-recovery helper.  Replaces the
          // prior guestRecover-with-wrong-payload path that silently
          // failed in the .catch().
          silentGuestRefresh().catch(() => {});
          return;
        }
      }
      const signOut = () => {
        setCurrentUser(null);
        setResonance(null);
        setOnboardingProgress(null);
        setUnreadCount(0);
      };
      // A login the desktop refused, while the desktop holds another login
      // of this window's account, gives way to that one and the window
      // stays signed in (owner 13 Dec; useStorageSync.restoreDesktopLogin).
      const refused = ev?.detail?.token;
      if (!refused) {
        signOut();
        return;
      }
      restoreDesktopLogin(refused).then((restored) => (restored ? fetchProfile() : signOut()));
    };
    window.addEventListener('auth:expired', handleExpiry);
    return () => window.removeEventListener('auth:expired', handleExpiry);
  }, [fetchProfile]);

  // Derived auth state
  const isAuthenticated = !!currentUser && !currentUser._pending;
  const userRole = currentUser?.role || null;
  const isGuest =
    currentUser?.role === 'guest' ||
    // Use the raw guest_mode flag (not session.status === 'guest')
    // because the original semantic only required guest_mode='true'
    // — guest_user_id may be transiently absent between the
    // registration request firing and the response landing.  Hook's
    // status='guest' requires BOTH; preserving exact original
    // behavior here keeps the SocialContext-derived-state test green.
    // Not while an account must sign in again ('pending'): that page is
    // anonymous, as Demopage treats it.
    (!currentUser && _authSession._raw.guest_mode
      && _authSession.status !== 'pending');
  const accessTier = useMemo(() => {
    if (currentUser?.role) return currentUser.role;
    // Authenticated user without role field defaults to 'flat'
    if (currentUser && !currentUser._pending) return 'flat';
    if (isGuest) return 'guest';
    return 'anonymous';
  }, [currentUser, isGuest]);

  return (
    <SocialContext.Provider
      value={{
        currentUser,
        setCurrentUser,
        fetchProfile,
        profileAnswer,
        resonance,
        fetchResonance,
        onboardingProgress,
        fetchOnboarding,
        currentSeason,
        setCurrentSeason,
        unreadCount,
        fetchUnread,
        loading,
        logout,
        authError,
        isAuthenticated,
        userRole,
        isGuest,
        accessTier,
      }}
    >
      {children}
    </SocialContext.Provider>
  );
}

export function useSocial() {
  return useContext(SocialContext);
}

export default SocialContext;
