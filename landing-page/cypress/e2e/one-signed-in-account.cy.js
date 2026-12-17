/// <reference types="cypress" />

/**
 * One signed-in account on every page (#254).
 *
 * Owner 10 Dec 2026, on installed #39: the Feed's YOU row and the agent
 * chat's account row named two different accounts 36 s apart.  Read live:
 * both were the one account the desktop is signed in as; the Feed named it
 * by its social profile's display name (asked once, when the app opened),
 * the chat by the sign-in's email (the session, which follows every
 * sign-in).  In code, the Feed asked who is signed in only when the app
 * opened, and its cache kept every Hevolve login (no dots) in one scope, so
 * after a second sign-in it was served the first account's profile.  The
 * owner's proof: after a sign-in and after a second sign-in, every page
 * names the same one account.
 *
 * Everything the page asks the network is stubbed: the cloud OTP endpoints,
 * the desktop's sign-in record (/api/storage/*) and the social API.  Pages
 * change through the router (history + popstate), never a reload, as a
 * person moving between the chat and the Feed does.
 */

const ACCOUNT_X = {
  token: 'cypress-login-x',
  user_id: '99001',
  email: 'x-account@example.com',
  // A profile name that is not the email, as on the owner's desktop.
  profile: {id: '99001', username: 'xhandle', display_name: 'Profile name of X'},
};
const ACCOUNT_Y = {
  token: 'cypress-login-y',
  user_id: '99002',
  email: 'y-account@example.com',
  profile: {id: '99002', username: 'yhandle', display_name: 'Profile name of Y'},
};
const BY_TOKEN = {
  [ACCOUNT_X.token]: ACCOUNT_X.profile,
  [ACCOUNT_Y.token]: ACCOUNT_Y.profile,
};

function stubTheNetwork() {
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
  // The social API knows a login by its token (HARTOS _get_user_from_token).
  cy.intercept('GET', '**/api/social/auth/me', (req) => {
    const auth = req.headers.authorization || '';
    const who = BY_TOKEN[auth.replace(/^Bearer /, '')];
    req.reply(who
      ? {statusCode: 200, body: {success: true, data: who}}
      : {statusCode: 401, body: {success: false, error: 'unknown_token'}});
  }).as('authMe');
  cy.intercept('POST', '**/api/storage/set', {statusCode: 200,
    body: {success: true}}).as('storageSet');
  cy.intercept('GET', '**/api/storage/get/*', {statusCode: 200,
    body: {success: false, error: 'Key not found'}});
  cy.intercept('POST', '**/data/login', {statusCode: 200,
    body: {success: true}}).as('sendOtp');
}

function goTo(path) {
  cy.window().then((win) => {
    win.history.pushState({}, '', path);
    win.dispatchEvent(new win.PopStateEvent('popstate'));
  });
}

function signInOnTheChatPage(account) {
  cy.intercept('POST', '**/data/varify_otp', {statusCode: 200, body: {
    access_token: account.token, user_id: account.user_id,
    email_address: account.email, refresh_token: 'r', expires_in: 3600,
  }}).as('verifyOtp');
  cy.contains(/Please login to talk to agent|Login|Log in/i, {timeout: 60000})
    .first().click({force: true});
  cy.contains('h2', 'User Sign in', {timeout: 60000}).should('exist');
  cy.contains('button', 'Email').click({force: true});
  cy.get('input[placeholder="Enter Email Address"]').type(account.email);
  cy.contains('button', 'GET OTP').click({force: true});
  cy.wait('@sendOtp');
  cy.get('input[placeholder="Enter OTP"]', {timeout: 60000}).type('123456');
  cy.contains('button', 'Verify OTP').click({force: true});
  cy.wait('@verifyOtp');
  cy.window().its('localStorage').invoke('getItem', 'access_token')
    .should('eq', account.token);
}

function signOutOnTheChatPage(account) {
  cy.contains('span', account.email, {timeout: 60000}).click({force: true});
  cy.contains('Logout', {timeout: 20000}).click({force: true});
  cy.window().its('localStorage').invoke('getItem', 'access_token')
    .should('be.null');
}

function theChatNames(account) {
  cy.contains('span', account.email, {timeout: 60000}).should('be.visible');
}

function theFeedNames(account, other) {
  // The YOU row names the account the social API knows by the login on
  // file: its profile name beside its @handle.
  cy.contains(`@${account.profile.username}`, {timeout: 60000})
    .parent()
    .should('contain', account.profile.display_name);
  if (other) cy.contains(`@${other.profile.username}`).should('not.exist');
}

describe('#254 one signed-in account on every page', () => {
  beforeEach(() => {
    cy.clearLocalStorage();
    stubTheNetwork();
    // Past the first-run language picker, as a11y-keyboard-nav.cy.js does.
    cy.on('window:before:load', (win) => {
      win.localStorage.setItem('hart_sealed', 'true');
    });
  });

  it('after a sign-in, the Feed and the chat name the same account', () => {
    cy.visit('/agents/Hevolve', {failOnStatusCode: false});
    cy.get('#root', {timeout: 120000}).should('exist');
    signInOnTheChatPage(ACCOUNT_X);
    theChatNames(ACCOUNT_X);
    goTo('/social');
    theFeedNames(ACCOUNT_X);
  });

  it('after a second sign-in, the Feed and the chat both name the second account', () => {
    cy.visit('/agents/Hevolve', {failOnStatusCode: false});
    cy.get('#root', {timeout: 120000}).should('exist');
    signInOnTheChatPage(ACCOUNT_X);
    goTo('/social');
    theFeedNames(ACCOUNT_X);
    goTo('/agents/Hevolve');
    signOutOnTheChatPage(ACCOUNT_X);
    goTo('/agents/Hevolve'); // the sign-out goes to '/'
    signInOnTheChatPage(ACCOUNT_Y);
    theChatNames(ACCOUNT_Y);
    goTo('/social');
    theFeedNames(ACCOUNT_Y, ACCOUNT_X);
  });
});

// #315 (owner's screenshot, 17 Dec, build #53): every card in All Agents showed the stock picture.
// The first list after a start came without portraits, GET /agents/sync stamps each stored record
// as updated now with image_url '', and that empty value won over the picture the re-read brought.
describe('#315 an agent of the account shows its own picture in All Agents', () => {
  const OWN = '/uploads/avatars/cypress_own_face.png';
  const row = (image_url) => ({prompt_id: 368, name: 'Rumi', type: 'local', source: 'local',
    create_agent: false, is_active: true, is_public: true, user_id: ACCOUNT_X.user_id,
    teacher_avatar_id: 1000000051, image_url, fillers: []});
  let listed;

  beforeEach(() => {
    cy.clearLocalStorage();
    stubTheNetwork();
    listed = [row('')];
    cy.intercept('GET', '**/prompts*', (req) =>
      req.reply({statusCode: 200, body: {prompts: listed, success: true, is_online: true}})).as('prompts');
    cy.intercept('GET', '**/agents/sync*', {statusCode: 200, body: {success: true,
      agents: [{prompt_id: 368, name: 'Rumi', image_url: '', teacher_avatar_id: 1000000051,
        updated_at: '2026-12-17T05:35:00'}]}}).as('sync');
    cy.intercept('GET', `**${OWN}`, {statusCode: 200, headers: {'content-type': 'image/svg+xml'},
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8"/></svg>'});
    cy.on('window:before:load', (win) => { win.localStorage.setItem('hart_sealed', 'true'); });
  });

  it('a picture the first list lacked shows when All Agents opens', () => {
    cy.visit('/agents/Hevolve', {failOnStatusCode: false});
    cy.get('#root', {timeout: 120000}).should('exist');
    signInOnTheChatPage(ACCOUNT_X);
    cy.wait('@sync', {timeout: 60000});
    cy.wait(2000);
    cy.then(() => { listed = [row(OWN)]; });
    cy.contains('button', 'View All Agents').click({force: true});
    cy.get('[aria-label="Talk to Rumi"] img.agent-card__img', {timeout: 20000})
      .should('have.attr', 'src', OWN);
  });
});
