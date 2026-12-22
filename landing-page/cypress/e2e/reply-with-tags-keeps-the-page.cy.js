/**
 * 18 Dec 2026: the desktop page fell to "Something went wrong ... Minified React error #137
 * (args: param)".  An agent reply carried leaked tool syntax ("...💕</parameter>\n<parameter=
 * expects_reply>\ntrue", gui_app.log 12:49:11), and the reply typewriter draws every part on the way:
 * the part ending "</parameter>\n<param" became a `param` holding a `param`, and React took the page.
 *
 * Owner 18 Dec: "escape and make em not crash when cant render".  The real page is sent that reply;
 * it types it out, the page stays, and the tags show as the text they are.
 *
 * Patterns from chat-llm-status.cy.js: guest localStorage, stubbed /prompts and /chat, force typing.
 */
describe('A reply that carries tags keeps the page', () => {
  const LEAKED =
    "You're so close! Take your time, my dear friend. We'll get there together! 💕</parameter>\n" +
    '<parameter=expects_reply>\ntrue';

  function stubApis() {
    cy.intercept('GET', '**/prompts*', {
      statusCode: 200,
      body: {
        prompts: [{
          prompt_id: 1, id: 'local_assistant', name: 'HART', prompt: 'You are a helpful assistant.',
          is_active: true, is_default: true, create_agent: false, type: 'local', user_id: 0,
          request_id: 'built-in-local', image_url: '', created_date: '2025-01-01T00:00:00',
        }],
        success: true, is_online: true,
      },
    }).as('getPrompts');
    cy.intercept('GET', '**/backend/health', {statusCode: 200, body: {status: 'healthy'}});
    cy.intercept('GET', '**/getprompt_all/**', {statusCode: 200, body: []});
    cy.intercept('GET', '**/getprompt/**', {statusCode: 200, body: []});
    cy.intercept('GET', '**/agents/sync*', {statusCode: 200, body: {agents: []}});
    cy.intercept('GET', '**/api/llm/status', {statusCode: 200, body: {available: true, setup_needed: false}});
    cy.intercept('POST', '**/chat', {
      statusCode: 200,
      body: {text: LEAKED, agent_id: 'local_assistant', agent_type: 'local', source: 'llama', success: true},
    }).as('postChat');
  }

  it('types the leaked reply out whole, tags as text, and the page stays', () => {
    stubApis();
    localStorage.removeItem('active_agent_id');
    localStorage.setItem('hart_sealed', 'true');
    localStorage.setItem('hart_name', 'CypressTest');
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'cypress_user_001');
    cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
    cy.wait('@getPrompts', {timeout: 300000});
    cy.get('textarea', {timeout: 300000}).first().type('Okay{enter}', {force: true});
    cy.wait('@postChat', {timeout: 60000});
    // The whole reply, typed to its last word, tags shown as text.
    cy.contains("We'll get there together!", {timeout: 60000});
    cy.contains('<parameter=expects_reply>', {timeout: 60000});
    cy.get('body').should('not.contain', 'Something went wrong');
    cy.get('param, parameter').should('not.exist');
  });

  // Audit 18 Dec: the morning's guard covered a reply's text, not the card rows.  A plan whose step
  // description comes as an object (the model's JSON, not a string) made React refuse it (#31) and
  // took the page.  Every row now sits in the shared ErrorBoundary: the card shows its own words.
  it('a plan card that cannot draw shows its words, and the page stays', () => {
    stubApis();
    cy.intercept('POST', '**/chat', {
      statusCode: 200,
      body: {
        text: 'Here is my proposed plan:', agent_status: 'Plan Mode', success: true,
        agent_id: 'local_assistant', agent_type: 'local', source: 'llama',
        agentic_plan: {steps: [{step_num: 1, description: {text: 'Find the ball'}}]},
      },
    }).as('postPlan');
    localStorage.removeItem('active_agent_id');
    localStorage.setItem('hart_sealed', 'true');
    localStorage.setItem('hart_name', 'CypressTest');
    localStorage.setItem('guest_mode', 'true');
    localStorage.setItem('guest_user_id', 'cypress_user_001');
    cy.visit('/local', {timeout: 60000, failOnStatusCode: false});
    cy.wait('@getPrompts', {timeout: 300000});
    cy.get('textarea', {timeout: 300000}).first().type('Plan it{enter}', {force: true});
    cy.wait('@postPlan', {timeout: 60000});
    cy.contains('Here is my proposed plan:', {timeout: 60000});
    cy.get('body').should('not.contain', 'Something went wrong');
    cy.get('textarea').first().should('be.visible');
  });
});
