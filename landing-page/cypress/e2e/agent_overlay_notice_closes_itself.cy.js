/// <reference types="cypress" />

/**
 * A notice over the agent page closes itself after its 15 s, even while the page draws again.
 *
 * hartos-d8 conformance sweep 13 (19 Dec 2026, board 10:43:22Z), read by avatar-lowvram: Demopage
 * hands AgentOverlay its onInlineChatCard as an inline arrow, so every page render gives the overlay a
 * new callback; the overlay's subscription runs again, and its cleanup cleared every card's
 * auto-dismiss timer and armed none again.  A notice shown before any page render (a typed letter, a
 * clip change) stayed up until closed by hand.  Since 17a3d4e2 (#96, cards live in the chat).
 *
 * Here the real page draws again because the person types: each letter changes ChatInterface's own
 * state (inputMessage), and ChatInterface renders the overlay.
 *
 * The page is seeded as demopage-agents.cy.js seeds it (HART sealed, welcome done, a guest), in
 * onBeforeLoad: without the seal Agent.js shows LightYourHART and the overlay never mounts (the first
 * run of this spec, 19 Dec 11:41Z, waited 60 s for a listener that never came).
 */
const seedPage = (win) => {
  win.localStorage.clear();
  win.localStorage.setItem('hart_sealed', 'true');
  win.localStorage.setItem('hart_language', 'en');
  win.localStorage.setItem('hart_name', 'CypressProbe');
  win.localStorage.setItem('welcome_done', 'true');
  win.localStorage.setItem('guest_mode', 'true');
  win.localStorage.setItem('guest_user_id', 'cypress-326-probe');
};

describe('AgentOverlay: a notice closes itself while the page draws again', () => {
  beforeEach(() => {
    // No backend: the default agent, no push stream, no WAMP (the dev-mode __realtimeService stands in).
    cy.intercept('GET', '**/prompts*', {statusCode: 200, body: {prompts: []}});
    cy.intercept('GET', '**/events/stream*', {statusCode: 204, body: ''});
    cy.intercept('GET', '**/api/wamp/ticket*', {statusCode: 404, body: ''});
  });

  it('a notice is gone 15 s after it showed, though the person typed meanwhile', () => {
    cy.viewport(1280, 800);
    cy.visit('/local', {timeout: 60000, failOnStatusCode: false, onBeforeLoad: seedPage});
    cy.window({timeout: 60000}).should((win) => {
      const rt = win.__realtimeService;
      const l = rt && rt._listeners && rt._listeners.get('agent.ui.update');
      const names = rt && rt._listeners ? Array.from(rt._listeners.keys()) : [];
      expect(l ? (l.size || l.length || 0) : 0,
        `the overlay's agent.ui.update listeners (registered: [${names.join('|')}])`)
        .to.be.greaterThan(0);
    });
    cy.get('textarea', {timeout: 30000}).first().should('be.visible');
    cy.window().then((win) => {
      win.__realtimeService._emit('agent.ui.update', {
        type: 'notification', msg_id: 'cy-notice-closes-1',
        title: 'Backup finished', message: 'All good.', severity: 'info',
      });
    });
    cy.contains('Backup finished', {timeout: 5000}).should('be.visible');
    // The page draws again while the notice shows.
    cy.get('textarea').first().type('hello', {force: true, delay: 300});
    cy.wait(4000);
    cy.get('textarea').first().type(' there', {force: true, delay: 300});
    // About 7 s have passed since it showed; it closes itself at 15 s.
    cy.contains('Backup finished', {timeout: 14000}).should('not.exist');
  });
});
