/// <reference types="cypress" />
/**
 * A line the page says itself names no voice the person never chose (#305).
 *
 * WHAT WENT WRONG (installed #52, 15 Dec 2026, 11:49:15 IST)
 *   The page spoke its welcome line through useTTS, which posted voice_id
 *   'en_US-amy-medium' - Piper's default, invented by the page (useTTS's
 *   default and Demopage's stored 'tts_voice') - to /tts/synthesize.  The
 *   active English voice was Kokoro; audio.cpp answered 500 "unknown Kokoro
 *   voice id", Nunba tore the worker down, and its restart took the GPU room a
 *   loading face had booked.  No person picks a voice on this page
 *   (TTSSettings is imported nowhere), so the id was never anyone's choice.
 *
 * WHERE IT STILL HAPPENS
 *   The welcome card is no longer reached (c12250f0: the speaker starts on).
 *   The page still says a line itself when its live connection is down
 *   (utils/ttsGuards.shouldSpeakLocalReply) and for a pushed message with no
 *   voice of its own.  This test takes the first road: a typed turn, the event
 *   stream closed.
 *
 * THE RULE
 *   A page line names a voice only when one was chosen.  With none, the
 *   request carries no voice at all, and the server's own voice rule picks the
 *   active engine's voice.  Every existing install already has the invented
 *   default stored, so the test starts with it in localStorage.
 *
 * Network stubbed (cy.intercept); nothing reaches a live app.
 */

const AGENT = {
  prompt_id: 305001,
  id: 305001,
  name: 'Cypress Welcome',
  prompt: 'A test agent.',
  is_active: true,
  is_public: false,
  create_agent: false,
  user_id: 0,
  image_url: '',
  created_date: '2025-01-01T00:00:00',
};

const REPLY = 'The kettle is on and the tea is nearly ready.';

const seed = (win) => {
  win.localStorage.setItem('hart_sealed', 'true');
  win.localStorage.setItem('hart_language', 'en');
  win.localStorage.setItem('hart_name', 'CypressProbe');
  win.localStorage.setItem('welcome_done', 'true');
  win.localStorage.setItem('guest_mode', 'true');
  win.localStorage.setItem('guest_user_id', 'cypress-305-probe');
  win.localStorage.setItem('nunba_media_mode', 'audio');
  // The speaker is on, as a person leaves it.
  win.localStorage.setItem('nunba_speech_consent', 'granted');
  win.localStorage.setItem('tts_enabled', 'true');
  // What every existing install already holds: the page's own invented default.
  win.localStorage.setItem('tts_voice', 'en_US-amy-medium');
};

const stubPage = () => {
  cy.intercept('GET', '**/prompts*', {statusCode: 200, body: {prompts: [AGENT], success: true, is_online: true}})
    .as('prompts');
  cy.intercept('GET', '**/getprompt_all/**', {statusCode: 200, body: []});
  cy.intercept('GET', '**/getprompt/**', {statusCode: 200, body: []});
  cy.intercept('GET', '**/api/llm/status', {
    statusCode: 200, body: {available: true, model_name: 'qwen-2.5', setup_needed: false}});
  cy.intercept('GET', '**/backend/health', {statusCode: 200, body: {status: 'healthy'}});
  cy.intercept('GET', '**/agents/sync*', {statusCode: 200, body: {agents: []}});
  cy.intercept('GET', '**/api/ai/bootstrap/status', {statusCode: 200, body: {steps: {}, phase: 'running'}});
  cy.intercept('GET', '**/events/stream*', {statusCode: 204, body: ''});
  cy.intercept('GET', '**/api/wamp/ticket*', {statusCode: 404, body: ''});
  cy.intercept('POST', '**/api/storage/set', {statusCode: 200, body: {success: true}});
  cy.intercept('GET', '**/tts/status', {statusCode: 200, body: {available: true, installed_voices: []}});
  cy.intercept('POST', '**/consent*', {statusCode: 200, body: {success: true}}).as('consent');
  // The turn's answer: words, and no sound from the server.
  cy.intercept('POST', '**/chat', {
    statusCode: 200, body: {text: REPLY, source: 'local', success: true}}).as('chat');
  cy.intercept('POST', '**/conversation', {statusCode: 200, body: {success: true}});
  // The line itself: answered with no audio, so the page's fallback path runs;
  // only the request the page sent matters here.
  cy.intercept('POST', '**/tts/synthesize', {statusCode: 503, body: {error: 'stubbed'}}).as('synth');
};

describe('Demopage - a line the page says itself names no voice nobody chose (#305)', () => {
  beforeEach(() => {
    cy.viewport(1280, 800);
  });

  it('#305 a reply the page reads aloud posts no Piper voice id, though one is stored', () => {
    stubPage();
    cy.visit('/local', {
      timeout: 60000,
      failOnStatusCode: false,
      onBeforeLoad: (win) => {
        seed(win);
        // The browser fallback voice stays silent in the test run.
        if (win.speechSynthesis) {
          cy.stub(win.speechSynthesis, 'speak');
        }
      },
    });
    cy.wait('@prompts', {timeout: 60000});
    cy.get('textarea', {timeout: 60000}).first().type('hello{enter}', {force: true});
    cy.wait('@chat', {timeout: 30000});
    cy.wait('@synth', {timeout: 30000}).then(({request}) => {
      const body = typeof request.body === 'string' ? JSON.parse(request.body) : request.body;
      expect(body.text, 'the reply, read aloud by the page').to.contain('The kettle is on');
      expect(body, 'no voice the person never chose').to.not.have.property('voice_id');
      expect(body, 'no voice under the other key either').to.not.have.property('voice');
    });
  });
});
