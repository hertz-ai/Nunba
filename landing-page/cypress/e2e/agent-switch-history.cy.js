/// <reference types="cypress" />

/**
 * Switching agent: one read of each thing, the newest 100 messages drawn, the
 * older ones on scrolling up (owner 13 Dec 2026).
 *
 * Owner's words: "changing agent takes a lot of time since yesterday";
 * "understand why we need redudant calls and why it's not cached in a variable
 * or something from each source with a TTL , yes load the last 100 messages
 * chunk first folowed by the older on scrolling up just like whatsapp teams
 * etc but do not rtegress there as well".
 *
 * Measured that day on the installed app: Speech Therapy (1000 stored rows)
 * drew 19,020 DOM nodes; each switch read GET /conversation?limit=1000 2-5
 * times and GET /prompts 2-6 times, and POSTed the chat it left twice.
 *
 * Everything the page asks the network is stubbed (/status, /prompts, the
 * social API, /api/storage/*, /conversation), as one-signed-in-account.cy.js
 * does.  Agent B has 300 rows on the server, newest first, paged by `before`
 * the way routes/db_routes.py answers.
 */

const agentA = {
  prompt_id: 54, name: 'Personalised Learning', type: 'local', create_agent: false,
  is_active: true, is_public: true, user_id: 0, image_url: '',
  created_date: '2024-11-19T10:24:38', description: 'Personalised lessons.',
};
const agentB = {
  prompt_id: 301, name: 'Science Tutor', type: 'local', create_agent: false,
  is_active: true, is_public: false, user_id: 999, image_url: '',
  created_date: '2025-06-15T10:00:00', description: 'Science lessons.',
};
const builtAgent = {
  prompt_id: 777, name: 'Face Test Kept', type: 'local', create_agent: false,
  is_active: true, is_public: false, user_id: 999, image_url: '',
  created_date: '2026-12-13T01:24:00', description: 'Built a moment ago.',
};
const A_URL = '/agents/personalised-learning?id=54';
// The chat's user and assistant bubbles (ChatMessageList), not the sidebar.
const ROWS = '.animate-slide-in-right, .animate-slide-in-left';
const CHAT = '[aria-label="Chat messages"]';

const pad = (i) => String(i).padStart(3, '0');
// Agent B's 300 rows, conv_id 1..300, a minute apart, as POST /conversation stores them.
const B_ROWS = Array.from({length: 300}, (_, i) => ({
  conv_id: i + 1,
  user_id: 'cypress_user_001',
  topic: 'agent_301',
  request: `B-q-${pad(i)}`,
  response: `B-a-${pad(i)}`,
  created_date: new Date(Date.UTC(2026, 11, 1) + i * 60000).toISOString().replace('.000Z', '+00:00'),
}));

let historyReads; // every GET /conversation: {topic, limit, before}
let promptReads; // every GET /prompts
let saves; // every POST /conversation body
let listed; // what GET /prompts answers

function stubTheNetwork() {
  cy.intercept('GET', '/status', {
    statusCode: 200,
    body: {status: 'operational', device_id: 'cypress', log_file: ''},
  });
  cy.intercept('GET', '**/prompts*', (req) => {
    promptReads.push(req.url);
    req.reply({statusCode: 200, body: {prompts: listed, success: true, is_online: true}});
  }).as('getPrompts');
  cy.intercept('GET', '**/api/social/**', {statusCode: 200,
    body: {success: true, data: [], meta: {has_more: false}}});
  cy.intercept('POST', '**/api/storage/set', {statusCode: 200, body: {success: true}});
  cy.intercept('GET', '**/api/storage/get/*', {statusCode: 200,
    body: {success: false, error: 'Key not found'}});
  cy.intercept('GET', '**/api/llm/status', {statusCode: 200,
    body: {available: true, model_name: 'qwen-2.5', setup_needed: false}});
  cy.intercept('GET', '**/api/ai/bootstrap/status', {statusCode: 200, body: {phase: 'done', steps: {}}});
  cy.intercept('GET', '**/backend/health', {statusCode: 200, body: {status: 'healthy'}});
  cy.intercept('GET', '**/agents/sync*', {statusCode: 200, body: {agents: []}});
  cy.intercept('GET', '**/getprompt_all/**', {statusCode: 200, body: []});
  cy.intercept('GET', '**/getprompt/**', {statusCode: 200, body: []});
  // An agent's rows, newest first, `limit` of them, older than `before` when given.
  cy.intercept('GET', '**/conversation*', (req) => {
    const q = new URL(req.url).searchParams;
    const topic = q.get('topic');
    const limit = Number(q.get('limit') || 100);
    const before = q.get('before');
    historyReads.push({topic, limit, before});
    const rows = (topic === 'agent_301' ? B_ROWS : [])
      .filter((r) => !before || r.created_date < before)
      .slice()
      .reverse()
      .slice(0, limit);
    req.reply({statusCode: 200, body: rows});
  }).as('history');
  cy.intercept('POST', '**/conversation', (req) => {
    saves.push(req.body);
    req.reply({statusCode: 200, body: {conv_id: saves.length}});
  }).as('save');
}

const seed = (extra) => (win) => {
  win.localStorage.setItem('hart_sealed', 'true');
  win.localStorage.setItem('hart_language', 'en');
  win.localStorage.setItem('hart_name', 'CypressTest');
  win.localStorage.setItem('guest_mode', 'true');
  win.localStorage.setItem('guest_user_id', 'cypress_user_001');
  win.localStorage.setItem('nunba_media_mode', 'text');
  if (extra) extra(win);
};

function openAgentFromAllAgents(agent) {
  cy.contains('button', 'View All Agents').click({force: true});
  cy.get(`[aria-label="Talk to ${agent.name}"]`, {timeout: 20000}).click({force: true});
  cy.location('search', {timeout: 20000}).should('eq', `?id=${agent.prompt_id}`);
}

function openAFromRecents() {
  cy.contains('h2', 'Recents').parent().contains('span', agentA.name).click({force: true});
  cy.location('search', {timeout: 20000}).should('eq', '?id=54');
}

// The box the chat scrolls in: the nearest ancestor of the message log that scrolls.
function chatBox() {
  return cy.get(CHAT, {timeout: 20000}).then(($log) => {
    const view = $log[0].ownerDocument.defaultView;
    let el = $log[0].parentElement;
    while (el && el.parentElement && !/(auto|scroll)/.test(view.getComputedStyle(el).overflowY)) {
      el = el.parentElement;
    }
    return el;
  });
}

function scrollChatToTop() {
  chatBox().then((el) => {
    cy.wrap(el).scrollTo('top', {ensureScrollable: false});
  });
  cy.wait(1000);
}

describe('switching agent loads its newest 100 messages once, older ones on scrolling up', () => {
  beforeEach(() => {
    historyReads = [];
    promptReads = [];
    saves = [];
    listed = [agentA, agentB];
    cy.clearLocalStorage();
    stubTheNetwork();
  });

  it('a switch to an agent with 300 stored rows draws its newest messages, at most 100, from one read', () => {
    cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false, onBeforeLoad: seed()});
    cy.wait('@getPrompts', {timeout: 300000});
    cy.wait(3000);

    let readsBefore;
    let promptsBefore;
    cy.then(() => {
      readsBefore = historyReads.length;
      promptsBefore = promptReads.length;
    });
    openAgentFromAllAgents(agentB);
    cy.contains(`${CHAT} ${ROWS}`, 'B-a-299', {timeout: 20000}).should('exist');
    cy.wait(3000); // every load of the switch has had its chance to read

    cy.get(CHAT).find(ROWS).its('length').should('be.within', 50, 100);
    cy.get(CHAT).should('contain', 'B-q-250').and('not.contain', 'B-a-249');
    cy.then(() => {
      const reads = historyReads.slice(readsBefore);
      expect(reads, 'GET /conversation for the switch').to.have.length(1);
      expect(reads[0]).to.include({topic: 'agent_301', limit: 100, before: null});
      // All Agents re-reads the list itself (#230); the switch adds no read of its own.
      expect(promptReads.length - promptsBefore, 'GET /prompts for the switch').to.be.at.most(1);
    });
  });

  it('scrolling the chat to the top draws the older messages held, then reads the page before them', () => {
    cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false, onBeforeLoad: seed()});
    cy.wait('@getPrompts', {timeout: 300000});
    cy.wait(3000);
    openAgentFromAllAgents(agentB);
    cy.contains(`${CHAT} ${ROWS}`, 'B-a-299', {timeout: 20000}).should('exist');
    cy.wait(2000);
    cy.get(CHAT).should('not.contain', 'B-q-200');

    let readsBefore;
    cy.then(() => { readsBefore = historyReads.length; });
    // The page holds the newest 100 rows (200 messages) and draws 100: the next 100 come
    // from what it holds, with no request.
    scrollChatToTop();
    cy.get(CHAT, {timeout: 20000}).should('contain', 'B-q-200');
    cy.then(() => expect(historyReads.length, 'no read for messages already held').to.eq(readsBefore));
    // The reader's rows stay in view: the box did not stay at its top.
    chatBox().should(($box) => {
      expect($box[0].scrollTop, 'scrollTop after the older rows were drawn').to.be.greaterThan(0);
    });

    // Nothing older held: the server's page before the oldest row, drawn above.
    scrollChatToTop();
    cy.get(CHAT, {timeout: 20000}).should('contain', 'B-q-150');
    cy.then(() => {
      const older = historyReads.slice(readsBefore).filter((r) => r.before);
      expect(older, 'GET /conversation with before').to.have.length(1);
      expect(older[0]).to.include({topic: 'agent_301', limit: 100, before: B_ROWS[200].created_date});
    });
    // The newest reply is still there, below.
    cy.get(CHAT).should('contain', 'B-a-299');
  });

  it('#230: an agent built since the page opened is in All Agents', () => {
    cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false, onBeforeLoad: seed()});
    cy.wait('@getPrompts', {timeout: 300000});
    cy.wait(3000);
    // Built by a chat turn on another surface: only the server's list names it.
    cy.then(() => { listed = [agentA, agentB, builtAgent]; });
    cy.contains('button', 'View All Agents').click({force: true});
    cy.get(`[aria-label="Talk to ${builtAgent.name}"]`, {timeout: 20000}).should('exist');
  });

  // rv_278 C1: the history read is how HARTOS learns an agent was opened (#195: it keeps or
  // warms the agent's face).  A switch back inside the cache's fresh window must still read.
  // A has no chat, so no save of A drops its cached rows: only the switch itself can.
  it('every switch to an agent reads its history once, a switch back too', () => {
    cy.visit(A_URL, {timeout: 60000, failOnStatusCode: false, onBeforeLoad: seed()});
    cy.wait('@getPrompts', {timeout: 300000});
    cy.wait(3000);
    cy.then(() => {
      expect(historyReads.filter((r) => r.topic === 'agent_54' && !r.before).length,
        "A's rows read at the first open").to.be.at.least(1);
    });

    const readsOf = (topic, from) => historyReads.slice(from).filter((r) => r.topic === topic && !r.before);
    let from;
    const step = (open, topic) => {
      cy.then(() => { from = historyReads.length; });
      open();
      cy.wait(2500);
      cy.then(() => expect(readsOf(topic, from), `GET /conversation for ${topic}`).to.have.length(1));
    };
    step(() => openAgentFromAllAgents(agentB), 'agent_301');
    step(openAFromRecents, 'agent_54');
    step(() => openAgentFromAllAgents(agentB), 'agent_301');
    step(openAFromRecents, 'agent_54');
  });
});
