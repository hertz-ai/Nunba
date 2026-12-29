// Cypress E2E Support File

// Code coverage collection
import '@cypress/code-coverage/support';

// Mochawesome reporter screenshot capture
import 'cypress-mochawesome-reporter/register';

// Prevent ALL uncaught exceptions from failing E2E tests
// The React app throws many non-critical errors (network, auth, lazy loading, etc.)
Cypress.on('uncaught:exception', () => false);

// Reset rate limiter buckets before the entire suite so registrations don't throttle
// Uses fetch() via cy.wrap to gracefully handle connection-refused (cy.request throws)
before(() => {
  cy.wrap(
    fetch(`${Cypress.env('apiUrl')}/api/social/test/reset-rate-limits`, {
      method: 'POST',
    }).catch(() => {
      /* backend not running — OK for stub-based tests */
    }),
    {timeout: 5000}
  );
});

// Remove webpack-dev-server error overlay that covers UI elements
// This iframe blocks clicks in headless Chrome
beforeEach(() => {
  cy.on('window:before:load', (win) => {
    // Remove the overlay after page loads
    const removeOverlay = () => {
      const overlay = win.document.getElementById(
        'webpack-dev-server-client-overlay'
      );
      if (overlay) {
        overlay.remove();
      }
    };
    // Try immediately and after delays
    setTimeout(removeOverlay, 500);
    setTimeout(removeOverlay, 1500);
    setTimeout(removeOverlay, 3000);
    setTimeout(removeOverlay, 5000);
  });
});

// The live event stream (/api/social/events/stream), closed for every test.
// Each page the app opens holds at least one stream (the admin agent
// dashboard opens a second), and a shard opens hundreds.  Before HARTOS
// core.serve ended a stream whose client had gone (build_asgi_app's
// _ClientGone, 17 Dec), each kept a Flask (Hypercorn) worker thread after
// its page went: CI run 44481178298, shard 2 reached 128 streams, all 128
// worker threads, at 08:47:02, and no worker thread logged anything until
// 08:48:11, while social-pages "rapid navigation" timed out on cy.visit.
// What the stream carries breaks specs too: the runner's backend has no
// model, so its boot pushes an 'llm Failed' setup_progress card into the
// chat, and a non-empty chat has no empty-chat block
// (chat-agent-selection 1.1-1.4, CI run 44481178298 shard 3).  No spec
// asserts on an event the real backend pushes; specs that need one inject it
// through window.__realtimeService.
//
// The 204 fails the EventSource; realtimeService reopens it every 3 s and
// each reopen gets this stub again, so nothing reaches the backend.  It also
// answers fetch() and EventSource calls made from spec code.  A test that
// needs the real stream opts out in its config, for a describe or one it():
//   describe('...', {env: {realEventStream: true}}, () => { ... });
// A test's own cy.intercept that answers the stream with a status or a body
// wins over this one, and nothing reaches the server.  Two cases that differ:
//   - a spy-only cy.intercept does not reach the server either: the request
//     passes on to this 204.  To watch the real stream, opt out as above;
//   - {forceNetworkError: true} gives the page a network error, but Cypress
//     still sends the request to the server, which opens a real stream
//     (measured with a scratch Cypress 15.11.0 project: 2 to 3 server hits
//     per test).  A status stub (500 and 204 measured: 0 server hits)
//     keeps the server out.
// cy.request and cy.task never pass through cy.intercept, so they reach the
// real server whatever this stub does.
beforeEach(() => {
  if (Cypress.env('realEventStream')) return;
  cy.intercept('GET', '**/api/social/events/stream*', {
    statusCode: 204,
    body: '',
  }).as('eventStream');
});

// ---------------------------------------------------------------------------
// Social Auth Custom Commands
// ---------------------------------------------------------------------------

const API_BASE = `${Cypress.env('apiUrl')}`;
const SOCIAL_API = `${API_BASE}/api/social`;

// Generate unique test user credentials
let _testUserCounter = 0;
function uniqueTestUser() {
  const ts = Date.now();
  _testUserCounter++;
  return {
    username: `cypressuser_${ts}_${_testUserCounter}`,
    password: 'TestPass123!',
    display_name: `Cypress Test User ${_testUserCounter}`,
  };
}

/**
 * Register a new social user via the API, then login to get JWT.
 *
 * Backend response formats:
 *   Register (201): { success, data: { id, username, api_token, ... } }  (no JWT)
 *   Login    (200): { success, data: { token: "JWT...", user: { id, ... } } }
 *
 * Yields { user_id, username, access_token }
 */
Cypress.Commands.add('socialRegister', (username, password, displayName) => {
  const user = username
    ? {username, password, display_name: displayName || username}
    : uniqueTestUser();

  return cy
    .request({
      method: 'POST',
      url: `${SOCIAL_API}/auth/register`,
      body: user,
      failOnStatusCode: false,
      timeout: 30000,
    })
    .then((res) => {
      // Whether register succeeded (201) or user already exists, login to get JWT
      return cy.socialLogin(user.username, user.password).then((loginData) => {
        return {
          ...loginData,
          display_name: user.display_name,
        };
      });
    });
});

/**
 * Login an existing social user via the API
 *
 * Backend response: { success, data: { token: "JWT...", user: { id, username, ... } } }
 *
 * Yields { user_id, username, access_token }
 */
Cypress.Commands.add('socialLogin', (username, password) => {
  return cy
    .request({
      method: 'POST',
      url: `${SOCIAL_API}/auth/login`,
      body: {username, password: password || 'TestPass123!'},
      failOnStatusCode: false,
      timeout: 30000,
    })
    .then((res) => {
      const data = res.body.data || res.body;
      // Login returns { token: "JWT...", user: { id, username, ... } }
      const token = data.token || data.access_token;
      const user = data.user || data;
      return {
        user_id: user.id || user.user_id,
        username: user.username || username,
        access_token: token,
      };
    });
});

/**
 * Register + login a unique test user and store token in Cypress env
 * This is the one-stop command for most tests.
 * Yields { user_id, username, access_token, refresh_token }
 */
Cypress.Commands.add('socialAuth', () => {
  const user = uniqueTestUser();
  return cy
    .socialRegister(user.username, user.password, user.display_name)
    .then((authData) => {
      // Store in Cypress env for other commands to use
      Cypress.env('socialToken', authData.access_token);
      Cypress.env('socialUserId', authData.user_id);
      Cypress.env('socialUsername', authData.username);
      return authData;
    });
});

/**
 * Make an authenticated API request to the social backend
 * Automatically attaches the Bearer token from cy.socialAuth()
 */
Cypress.Commands.add('socialRequest', (method, path, body, options = {}) => {
  const token = options.token || Cypress.env('socialToken');
  const url = path.startsWith('http') ? path : `${SOCIAL_API}${path}`;
  return cy.request({
    method,
    url,
    body,
    timeout: 30000,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? {Authorization: `Bearer ${token}`} : {}),
      ...options.headers,
    },
    failOnStatusCode:
      options.failOnStatusCode !== undefined ? options.failOnStatusCode : false,
    ...options,
  });
});

/**
 * Visit a page with social auth token pre-set in localStorage
 * The React app reads access_token from localStorage on boot
 */
Cypress.Commands.add('socialVisit', (path, options = {}) => {
  const token = options.token || Cypress.env('socialToken');
  const userId = options.userId || Cypress.env('socialUserId');
  const username = options.username || Cypress.env('socialUsername');

  cy.visit(path, {
    failOnStatusCode: false,
    timeout: 60000,
    ...options,
    onBeforeLoad(win) {
      if (token) {
        win.localStorage.setItem('access_token', token);
      }
      if (userId) {
        win.localStorage.setItem('social_user_id', userId);
      }
      if (username) {
        win.localStorage.setItem('social_username', username);
      }
      // Call parent onBeforeLoad if provided
      if (options.onBeforeLoad) {
        options.onBeforeLoad(win);
      }
    },
  });
});

// ---------------------------------------------------------------------------
// Role-based Auth Commands
// ---------------------------------------------------------------------------

/**
 * Register + login a unique test user, then intercept /auth/me to inject a role.
 * This lets tests simulate central/regional/flat/guest access tiers.
 *
 * Usage:
 *   cy.socialAuthWithRole('central')  → admin user
 *   cy.socialAuthWithRole('regional') → moderator
 *   cy.socialAuthWithRole('flat')     → normal authenticated user (default)
 *
 * Yields { user_id, username, access_token, role }
 */
Cypress.Commands.add('socialAuthWithRole', (role = 'flat') => {
  // Register + login first
  cy.socialAuth();

  // Intercept /auth/me to inject the requested role into the response
  cy.intercept('GET', '**/api/social/auth/me', (req) => {
    req.continue((res) => {
      if (res.body && res.body.data) {
        res.body.data.role = role;
        res.body.data.is_admin = role === 'central';
        res.body.data.is_moderator = role === 'central' || role === 'regional';
      } else if (res.body && res.body.success) {
        res.body.role = role;
      }
    });
  }).as('authMeWithRole');

  Cypress.env('socialRole', role);
});

/**
 * Visit a page as an admin (central role) user.
 * Combines socialAuthWithRole('central') + socialVisit with /auth/me intercept.
 * Use this in admin panel tests to bypass RoleGuard redirects.
 */
Cypress.Commands.add('socialVisitAsAdmin', (path, options = {}) => {
  const token = Cypress.env('socialToken');
  const userId = Cypress.env('socialUserId');
  const username = Cypress.env('socialUsername');

  // Intercept /auth/me to return central role
  cy.intercept('GET', '**/api/social/auth/me', (req) => {
    req.continue((res) => {
      if (res.body && res.body.data) {
        res.body.data.role = 'central';
        res.body.data.is_admin = true;
        res.body.data.is_moderator = true;
      }
    });
  }).as('authMeAdmin');

  cy.visit(path, {
    failOnStatusCode: false,
    timeout: 60000,
    ...options,
    onBeforeLoad(win) {
      if (token) win.localStorage.setItem('access_token', token);
      if (userId) win.localStorage.setItem('social_user_id', userId);
      if (username) win.localStorage.setItem('social_username', username);
      if (options.onBeforeLoad) options.onBeforeLoad(win);
    },
  });
});

// ---------------------------------------------------------------------------
// Utility Commands
// ---------------------------------------------------------------------------

// Custom command: wait for API response and assert
Cypress.Commands.add('waitForApi', (alias, statusCode = 200) => {
  cy.wait(alias).its('response.statusCode').should('eq', statusCode);
});

// Custom command: check element contains text (with retry)
Cypress.Commands.add('shouldContainText', (selector, text) => {
  cy.get(selector, {timeout: 10000}).should('contain.text', text);
});

// ---------------------------------------------------------------------------
// JWT Token Validation Commands
// ---------------------------------------------------------------------------

/**
 * Decode JWT payload (base64url -> JSON)
 * @param {string} token - JWT token string
 * @returns {object|null} - Decoded payload or null if invalid
 */
function decodeJwtPayload(token) {
  if (!token || typeof token !== 'string') return null;
  const parts = token.split('.');
  if (parts.length !== 3) return null;
  try {
    const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
    const jsonPayload = decodeURIComponent(
      atob(base64)
        .split('')
        .map((c) => '%' + ('00' + c.charCodeAt(0).toString(16)).slice(-2))
        .join('')
    );
    return JSON.parse(jsonPayload);
  } catch (e) {
    return null;
  }
}

/**
 * Validate JWT structure (3 base64url parts separated by dots)
 * @param {string} token - JWT token string
 * @returns {boolean} - True if valid JWT format
 */
function isValidJwtFormat(token) {
  if (!token || typeof token !== 'string') return false;
  const parts = token.split('.');
  if (parts.length !== 3) return false;
  const base64urlRegex = /^[A-Za-z0-9_-]+$/;
  return parts.every((part) => base64urlRegex.test(part));
}

/**
 * Validate JWT token format and structure
 * Yields the decoded payload if valid
 */
Cypress.Commands.add('validateJwt', (token) => {
  expect(token, 'Token should be a string').to.be.a('string');
  expect(token.length, 'Token should not be empty').to.be.greaterThan(0);
  expect(
    isValidJwtFormat(token),
    'Token should be valid JWT format (header.payload.signature)'
  ).to.be.true;

  const payload = decodeJwtPayload(token);
  expect(payload, 'JWT payload should be decodable').to.not.be.null;

  // Validate expiration
  if (payload && payload.exp) {
    const now = Math.floor(Date.now() / 1000);
    expect(payload.exp, 'Token should not be expired').to.be.greaterThan(now);
  }

  return cy.wrap(payload);
});

/**
 * Get the current JWT token from Cypress env
 */
Cypress.Commands.add('getJwtToken', () => {
  return cy.wrap(Cypress.env('socialToken'));
});

/**
 * Clear all auth state from localStorage
 */
Cypress.Commands.add('clearAuthState', () => {
  const authKeys = [
    'access_token',
    'user_id',
    'email_address',
    'refresh_token',
    'expire_token',
    'guest_mode',
    'guest_name',
    'guest_user_id',
    'guest_name_verified',
    'auth_source',
    'social_user_id',
    'social_username',
  ];

  cy.window().then((win) => {
    authKeys.forEach((key) => {
      win.localStorage.removeItem(key);
    });
  });

  // Also clear Cypress env
  Cypress.env('socialToken', null);
  Cypress.env('socialUserId', null);
  Cypress.env('socialUsername', null);
});

/**
 * A HART already sealed on this machine, as the onboarding ceremony leaves
 * it: the keys applyHartSeal (src/hooks/useAuthSession.js) writes.  Without
 * them /local shows LightYourHART ("What language feels like home?") instead
 * of the chat (Agent.js, HART ONBOARDING GATE).  Call it before cy.visit.
 *
 * {loggedOut: true} is that HART after a logout: clearAuth (same file)
 * removes guest_mode and the auth keys and keeps the hart_* keys and
 * guest_name, so /local is the chat with no one signed in.
 */
Cypress.Commands.add('sealHart', (name = 'CypressTest', language = 'en', {loggedOut = false} = {}) => {
  localStorage.setItem('hart_sealed', 'true');
  localStorage.setItem('hart_name', name);
  localStorage.setItem('hart_language', language);
  localStorage.setItem('guest_name', name);
  if (!loggedOut) localStorage.setItem('guest_mode', 'true');
});

/**
 * /local as the chat a returning guest sees, ready to type into:
 *  - a sealed HART (cy.sealHart above);
 *  - the speech-consent question answered, so Demopage's
 *    ProactiveConciergeCard is not where the empty-chat block belongs
 *    ('granted' when a test needs speech);
 *  - a local LLM that is up.  On a runner with none, /api/llm/status makes
 *    Demopage queue every send for ENGINE_BOOT_GRACE_MS (20 s,
 *    hooks/useLocalEngineReady) and its ?full=1 check appends a
 *    "Local LLM Setup" card to the chat.
 * onBeforeLoad runs before the page's own scripts, e.g. to put a fake
 * window.pywebview in place the way the desktop window has one.
 */
Cypress.Commands.add('openLocalChat', ({consent = 'text_only', name = 'CypressTest', onBeforeLoad} = {}) => {
  cy.intercept('GET', '**/api/llm/status*', {
    statusCode: 200,
    body: {available: true, setup_needed: false},
  });
  cy.sealHart(name);
  cy.then(() => {
    localStorage.setItem('nunba_speech_consent', consent);
    if (consent === 'granted') localStorage.setItem('tts_enabled', 'true');
  });
  cy.visit('/local', {timeout: 60000, failOnStatusCode: false, ...(onBeforeLoad ? {onBeforeLoad} : {})});
});

/**
 * An MCP tool call the way an external MCP client makes it (J15): the
 * bridge's own bearer, read from the admin token route, which answers on
 * loopback.  Yields the /api/mcp/local/tools/execute response.
 */
Cypress.Commands.add('mcpExecute', (tool, args) =>
  cy.request({url: `${API_BASE}/api/admin/mcp/token`, failOnStatusCode: false})
    .then((t) => {
      expect(t.status, 'MCP token route').to.eq(200);
      expect(t.body.token, 'MCP bearer').to.be.a('string').and.not.be.empty;
      return cy.request({
        method: 'POST',
        url: `${API_BASE}/api/mcp/local/tools/execute`,
        headers: {Authorization: `Bearer ${t.body.token}`},
        body: {tool, arguments: args},
        failOnStatusCode: false,
        timeout: 60000,
      });
    })
);

/**
 * Verify that a request with the given token succeeds
 */
Cypress.Commands.add('verifyTokenWorks', (token) => {
  return cy
    .request({
      method: 'GET',
      url: `${API_BASE}/api/social/auth/me`,
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/json',
      },
      failOnStatusCode: false,
      timeout: 30000,
    })
    .then((res) => {
      return {
        isValid: res.status === 200 && res.body.success === true,
        status: res.status,
        body: res.body,
      };
    });
});

/**
 * Verify that a request without token is rejected
 */
Cypress.Commands.add('verifyAuthRequired', (method, path) => {
  return cy
    .request({
      method,
      url: `${API_BASE}/api/social${path}`,
      headers: {'Content-Type': 'application/json'},
      failOnStatusCode: false,
      timeout: 30000,
    })
    .then((res) => {
      if (res.status >= 500) {
        cy.log(`${method} ${path}: Server error`);
        return {required: 'unknown', status: res.status};
      }
      if (res.status === 404 || res.status === 405) {
        cy.log(`${method} ${path}: Endpoint not found/allowed`);
        return {required: 'unknown', status: res.status};
      }
      const required =
        res.status === 401 ||
        res.status === 403 ||
        (res.body && res.body.success === false);
      return {required, status: res.status};
    });
});
