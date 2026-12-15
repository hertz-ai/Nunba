/// <reference types="cypress" />

/**
 * A window holding an older login of its account takes the desktop's own
 * login (13 Dec).
 *
 * Owner 13 Dec 2026, on installed #46: "Something changed in nunba and it
 * lost its login in nunba desktop and localhost".  Read live (gui_app.log
 * 11:19:26-27 IST): a localhost tab still held an older cloud login of the
 * same account; the desktop refused it (unknown_token) and the page said
 * "Session expired".  The desktop keeps one login per account, changed only
 * by a sign-in or a sign-out (app.py set_storage, tests/test_desktop_owner_
 * identity.py); a window whose login is refused asks the desktop for its
 * login and goes on with it when it is the same account
 * (useStorageSync.restoreDesktopLogin, called from SocialContext's
 * refused-login handler).  A window of another account, and a login the
 * desktop itself no longer has, still sign the window out (review
 * rv_login1213 C1).
 *
 * The window signs in through the real OTP screen (as one-signed-in-account
 * does), so its account is the page's own encrypted record.  Everything the
 * page asks the network is stubbed: the cloud OTP endpoints, the desktop's
 * sign-in record (/api/storage/*) and the social API, which knows a login
 * by its token (HARTOS _get_user_from_token).
 */

const ACCOUNT = {
  user_id: '99001',
  email: 'x-account@example.com',
  profile: {id: '99001', username: 'xhandle', display_name: 'Profile name of X'},
};
const OTHER_ACCOUNT_ID = '99002';
const WINDOW_LOGIN = 'cypress-window-login-x';   // the sign-in's, refused
const DESKTOP_LOGIN = 'cypress-desktop-login-x'; // the desktop's, known

function stubTheNetwork(record) {
  cy.intercept('GET', '/status', {
    statusCode: 200,
    body: {status: 'operational', device_id: 'cypress', log_file: ''},
  });
  cy.intercept('GET', '**/prompts*', {
    statusCode: 200,
    body: {prompts: [{prompt_id: 54, name: 'Hevolve', is_public: true,
      is_active: true, image_url: '', teacher_image_url: '',
      video_text: 'This is Static Description'}]},
  });
  cy.intercept('GET', '**/api/social/**', {statusCode: 200,
    body: {success: true, data: [], meta: {has_more: false}}});
  // Only the desktop's login is known; the window's own is refused.
  cy.intercept('GET', '**/api/social/auth/me', (req) => {
    const auth = (req.headers.authorization || '').replace(/^Bearer /, '');
    req.reply(auth === DESKTOP_LOGIN
      ? {statusCode: 200, body: {success: true, data: ACCOUNT.profile}}
      : {statusCode: 401, body: {success: false, error: 'unknown_token'}});
  }).as('authMe');
  cy.intercept('POST', '**/api/storage/set', {statusCode: 200,
    body: {success: true}}).as('storageSet');
  // What the desktop holds is read only after the sign-in: before it, the
  // page starts signed out (an empty record), as a fresh tab does.  The keys
  // read after the sign-in are kept, so a case can wait for the restore's
  // own reads before it calls the window signed out.
  let held = {};
  const readsAfterSignIn = [];
  const readsBeforeSignIn = [];
  cy.intercept('GET', '**/api/storage/get/*', (req) => {
    const key = req.url.split('/').pop().split('?')[0];
    if (held === record) readsAfterSignIn.push(key);
    else readsBeforeSignIn.push(key);
    req.reply(held[key]
      ? {statusCode: 200, body: {success: true, data: held[key]}}
      : {statusCode: 200, body: {success: false, error: 'Key not found'}});
  });
  cy.intercept('POST', '**/data/login', {statusCode: 200,
    body: {success: true}}).as('sendOtp');
  cy.intercept('POST', '**/data/varify_otp', (req) => {
    held = record; // the desktop now holds its login (another window's sign-in)
    req.reply({statusCode: 200, body: {
      access_token: WINDOW_LOGIN, user_id: ACCOUNT.user_id,
      email_address: ACCOUNT.email, refresh_token: 'r', expires_in: 3600,
    }});
  }).as('verifyOtp');
  return {readsAfterSignIn, readsBeforeSignIn};
}

function signInOnTheChatPage(reads) {
  cy.visit('/agents/Hevolve', {
    failOnStatusCode: false,
    onBeforeLoad(win) {
      win.localStorage.clear();
      win.localStorage.setItem('hart_sealed', 'true');
    },
  });
  cy.get('#root', {timeout: 120000}).should('exist');
  // The start-up hydration (useStorageSync) reads the empty record once and
  // retries the login 4 times over ~7.5 s; a sign-in inside that window let
  // the retry, not the refused-login restore, write the desktop's record
  // (13 Dec run: the other-account case took the desktop's login that way).
  cy.wrap(reads.readsBeforeSignIn, {timeout: 30000}).should((r) => {
    expect(r.filter((k) => k === 'access_token').length).to.be.at.least(5);
  });
  cy.contains(/Please login to talk to agent|Login|Log in/i, {timeout: 60000})
    .first().click({force: true});
  cy.contains('h2', 'User Sign in', {timeout: 60000}).should('exist');
  cy.contains('button', 'Email').click({force: true});
  cy.get('input[placeholder="Enter Email Address"]').type(ACCOUNT.email);
  cy.contains('button', 'GET OTP').click({force: true});
  cy.wait('@sendOtp');
  cy.get('input[placeholder="Enter OTP"]', {timeout: 60000}).type('123456');
  cy.contains('button', 'Verify OTP').click({force: true});
  cy.wait('@verifyOtp');
  cy.wait('@authMe', {timeout: 60000}); // the window's login, refused
}

// Signed out only once the restore has asked the desktop for its login and
// account and had time to act on them: just after the 401 the window holds no
// login on any build, so asserting then proves nothing (review rv_login1213,
// delta nit 1).
function theRestoreDecided(reads) {
  cy.wrap(reads, {timeout: 60000}).should((r) => {
    expect(r).to.include.members(['access_token', 'user_id']);
  });
  cy.wait(1500);
}

function theWindowHolds(login) {
  cy.window({timeout: 60000}).its('localStorage')
    .invoke('getItem', 'access_token').should('eq', login);
}

describe('a window with an older login of its account takes the desktop\'s login', () => {
  it('the same account: the window goes on with the desktop\'s login, signed in', () => {
    const reads = stubTheNetwork({access_token: DESKTOP_LOGIN, user_id: ACCOUNT.user_id,
      email: ACCOUNT.email});
    signInOnTheChatPage(reads);
    theWindowHolds(DESKTOP_LOGIN);
    cy.contains('span', ACCOUNT.email, {timeout: 60000}).should('be.visible');
    cy.contains('Please login to talk to agent').should('not.exist');
  });

  it('another account on the desktop: the window is signed out, not given its login', () => {
    const reads = stubTheNetwork({access_token: DESKTOP_LOGIN,
      user_id: OTHER_ACCOUNT_ID, email: 'y-account@example.com'});
    signInOnTheChatPage(reads);
    theRestoreDecided(reads.readsAfterSignIn);
    theWindowHolds(null);
  });

  it('a login the desktop itself no longer has: the window is signed out', () => {
    const reads = stubTheNetwork({access_token: WINDOW_LOGIN,
      user_id: ACCOUNT.user_id, email: ACCOUNT.email});
    signInOnTheChatPage(reads);
    theRestoreDecided(reads.readsAfterSignIn);
    theWindowHolds(null);
  });
});
