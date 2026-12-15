/**
 * The landing hero's INFINITE animations stop once the person is in the chat.
 *
 * DEFECT (measured 13 Dec on the installed page, headless Edge): after the
 * hero -> chat crossfade, <section id="hero-section"> stays mounted at
 * opacity 0 behind the chat, and its infinite CSS animations (particleFloat on
 * ~40 dots, heroFloat on the hero image in video mode) ran forever. Stopping
 * only those took 12 s of idle main-thread work from 3.17 s to 1.62 s and
 * style recalcs from 201 to 1.
 *
 * PROPERTY under test, read from the browser's own animation list
 * (document.getAnimations()), not from source text:
 *   - while the hero is on screen, its infinite animations RUN (so this spec
 *     cannot pass by deleting them);
 *   - once the chat is entered and the 2 s fade is over, NO infinite animation
 *     inside #hero-section is running.
 * heroBtnPulse is finite (3 iterations) and is outside the property.
 *
 * Page setup follows voice-orb-landscape.cy.js / orb-orientation-resize.cy.js
 * (same seed + stubs); the agent list is a stub, so it runs on the dev server too.
 */

const APP = Cypress.env('APP_URL') || 'http://localhost:5000';

/** Agent.js HERO_FADE_MS: the hero's opacity fade-out. */
const HERO_FADE_MS = 2000;

const seedHart = (mode) => (win) => {
  // Agent.js gates on hartSealed <- useAuthSession reads 'hart_sealed'.
  win.localStorage.setItem('hart_sealed', 'true');
  win.localStorage.setItem('hart_language', 'en');
  win.localStorage.setItem('hart_name', 'CypressProbe');
  win.localStorage.setItem('hart_emoji', '✨');
  win.localStorage.setItem('guest_mode', 'true');
  win.localStorage.setItem('guest_user_id', 'cypress-hero-idle-probe');
  // 'video' mounts the hero image (heroFloat); 'audio' does not.
  win.localStorage.setItem('nunba_media_mode', mode);
};

/** One plain agent (no face), shaped like demopage-agents.cy.js's fixtures. */
const PLAIN_AGENT = {
  prompt_id: 990275, id: 990275, name: 'Cypress Hero 275', type: 'local',
  create_agent: false, is_active: true, is_public: false, user_id: 999, image_url: '',
  created_date: '2026-12-13T00:00:00', description: 'Plain agent.',
};

const stub = () => {
  cy.intercept('GET', '**/api/social/peers', {statusCode: 200, body: {success: true, peers: [], count: 0, remote_count: 0}});
  cy.intercept('GET', '**/backend/health', {statusCode: 200, body: {status: 'ok'}});
  // The hero's image host (Agent.js): a slow host would hold cy.visit's load event past the hero (rv_hero N1).
  cy.intercept('GET', 'https://azurekong.hertzai.com/**', {statusCode: 404});
  // The hero shows for max(2 s, Demopage onReady). Holding the agent list back
  // lets Demopage's 5 s safety timer fire onReady instead, so the "hero on
  // screen" window is ~5 s rather than 2 s; the real response still arrives.
  // Stubbed like demopage-agents.cy.js (the page's API base may be a dead port).
  cy.intercept('GET', '**/prompts*', {statusCode: 200, body: {prompts: [PLAIN_AGENT]}, delay: 6000});
};

/** Names of RUNNING, INFINITE animations whose target is inside #hero-section. */
const heroInfiniteRunning = (win) => {
  const hero = win.document.getElementById('hero-section');
  if (!hero) return null;
  return win.document.getAnimations()
    .filter((a) => {
      const t = a.effect && a.effect.target;
      return a.playState === 'running' && t && hero.contains(t)
        && a.effect.getComputedTiming().iterations === Infinity;
    })
    .map((a) => a.animationName || '(unnamed)');
};

['audio', 'video'].forEach((mode) => {
  const expected = mode === 'video' ? ['particleFloat', 'heroFloat'] : ['particleFloat'];

  describe(`hero infinite animations, ${mode} mode`, () => {
    beforeEach(() => {
      stub();
      cy.viewport(1280, 720);
      cy.visit(`${APP}/local`, {failOnStatusCode: false, onBeforeLoad: seedHart(mode)});
    });

    it(`run while the hero is on screen (${expected.join(' + ')})`, () => {
      cy.window({timeout: 10000}).should((win) => {
        const hero = win.document.getElementById('hero-section');
        expect(hero, '#hero-section mounted').to.exist;
        expect(hero.style.opacity, 'hero still on screen (inline opacity)').to.eq('1');
        const names = heroInfiniteRunning(win);
        expected.forEach((n) => {
          expect(names, `running infinite animations in the visible hero: [${names}]`).to.include(n);
        });
      });
    });

    it('stop once the chat is entered and the fade is over', () => {
      // Chat entered: Agent.js flips heroVisible -> demo takes the pointer,
      // hero goes to opacity 0 but stays mounted behind the chat.
      cy.get('#demo-section', {timeout: 30000}).should('have.css', 'pointer-events', 'auto');
      cy.get('#hero-section').should(($h) => {
        expect($h[0].style.opacity, 'hero faded out').to.eq('0');
      });
      cy.wait(HERO_FADE_MS + 500);
      cy.window({timeout: 4000}).should((win) => {
        const hero = win.document.getElementById('hero-section');
        // Not vacuous: the hero (and its ~40 particle dots) are still in the DOM.
        expect(hero, '#hero-section still mounted behind the chat').to.exist;
        expect(hero.querySelectorAll('div').length, 'particle dots still mounted').to.be.greaterThan(40);
        const names = heroInfiniteRunning(win);
        expect(
          names,
          `infinite animations still running inside the hidden hero: [${names}]`,
        ).to.deep.eq([]);
      });
    });
  });
});
