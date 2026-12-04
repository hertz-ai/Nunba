/**
 * A message sent while the agent is busy goes to the server at once.
 *
 * Owner 2026-12-01: a message sent while busy "shd be automatically associated
 * and understood in context means when the server can accept that request and
 * add it part of its next request to LLM while still processing previous
 * message", and then: "do it, this is just a check before if there is a
 * response for last request and append as new user message".  HARTOS now
 * reads a message that finds the conversation busy in the running turn's next
 * model call (hartos.helper.joins_kept_words).  The page held such a message
 * in its queue while the previous send's answer was still coming (`loading`,
 * up to 10 s after that send), so it reached HARTOS late, often after the
 * turn it belonged to had ended.
 *
 * The holds that are routing, not busy, stay: the local engine's boot grace
 * and the agent list still loading (pagesSourceShape.test.js pins the drain).
 *
 * Only an agent's conversation has a running turn to join: HARTOS admits a
 * turn, one at a time, only when it carries an agent id
 * (hart_intelligence_entry._admit_chat_turn).  The default assistant's sends
 * carry none (0, as does an orphan ghost's), so a second one would run beside
 * the first.  There the page keeps a short hold: up to 2.5 s after the last
 * send while that answer is coming (review rv_4c0b F2; owner 2026-12-02
 * "make it 2.5 seconds", was 10 s).  The value is read from the page's own
 * declaration (DEFAULT_ASSISTANT_SEND_HOLD_MS), not restated here.
 *
 * handleSend's lines up to the routing are cut out of Demopage.js and run as
 * written, with the page's state stubbed (the pattern of
 * openMicAddressed.test.js): a send that passes them goes on to be routed and
 * posted; a held one returns into the queue.
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

const HEAD = '  const handleSend = async (how) => {';
const UNTIL_ROUTING = cut(HEAD, '    // The agent this turn goes to.').replace(HEAD, '');
// The page's own declaration of the default assistant's hold, run as written.
const HOLD_DECL = cut('const DEFAULT_ASSISTANT_SEND_HOLD_MS =', ';');
// eslint-disable-next-line no-new-func
const DEFAULT_ASSISTANT_SEND_HOLD_MS = new Function(`${HOLD_DECL}; return DEFAULT_ASSISTANT_SEND_HOLD_MS;`)();

// An agent's conversation, the default local assistant (no agent id), and an
// orphan ghost (an agent whose prompt is gone: it sends as the default).
const AGENT = {prompt_id: 95568353503, type: 'local', name: 'Speech Buddy'};
const DEFAULT_ASSISTANT = {id: 'local_assistant', type: 'local', name: 'Nunba'};
const ORPHAN = {prompt_id: 77, type: 'orphan', name: 'Gone agent'};
const BUSY_1S = {loading: true, lastMessageSentAtRef: {current: Date.now() - 1000}};

// The person types `text` and presses send, with the page in `state`.
function send(text, state) {
  const out = {queued: [], goesOn: false};
  const scope = {
    how: undefined,
    inputMessage: text,
    fileUrl: null, userImage: null,
    loading: false, engineReady: true, agentsLoading: false,
    currentAgent: AGENT,
    lastMessageSentAtRef: {current: 0}, chatMountAtRef: {current: 0},
    ENGINE_BOOT_GRACE_MS: 20000,
    DEFAULT_ASSISTANT_SEND_HOLD_MS,
    window: {location: {origin: 'http://localhost:5000', pathname: '/local'}},
    getTtsAudioElement: () => null,
    cutEarlierSpeechRef: {current: () => {}},
    logger: {log: () => {}},
    console: {log: () => {}},
    setCurrentThinkingId: () => {}, setThinkingStartTime: () => {},
    setMessageQueue: (v) => { out.queued = typeof v === 'function' ? v(out.queued) : v; },
    setInputMessage: () => {},
    ...state,
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  out.goesOn = new Function(...names, `${UNTIL_ROUTING}\nreturn true;`)(
    ...names.map((n) => scope[n])) === true;
  return out;
}

describe('a message sent while the agent is busy', () => {
  test('goes to the server at once, one second after the last send, while its answer is still coming', () => {
    const page = send('and a cat', {...BUSY_1S, currentAgent: AGENT});

    expect(page.queued).toEqual([]);
    expect(page.goesOn).toBe(true);
  });

  test.each([
    ['the default assistant', DEFAULT_ASSISTANT],
    ['the default assistant, its id 0', {...DEFAULT_ASSISTANT, prompt_id: 0}],
    ['an orphan ghost, which sends as the default', ORPHAN],
  ])('to %s waits, as before: there is no running turn to join', (_name, agent) => {
    const page = send('and a cat', {...BUSY_1S, currentAgent: agent});

    expect(page.goesOn).toBe(false);
    expect(page.queued.map((m) => m.text)).toEqual(['and a cat']);
  });

  test('the default assistant holds for 2.5 s (owner 2026-12-02)', () => {
    expect(DEFAULT_ASSISTANT_SEND_HOLD_MS).toBe(2500);
  });

  test('to the default assistant waits 2 s after the last send, while that answer is coming', () => {
    const page = send('and a cat', {loading: true, currentAgent: DEFAULT_ASSISTANT,
                                    lastMessageSentAtRef: {current: Date.now() - 2000}});

    expect(page.goesOn).toBe(false);
    expect(page.queued.map((m) => m.text)).toEqual(['and a cat']);
  });

  test('to the default assistant goes at once 3 s after the last send, past the 2.5 s hold', () => {
    const page = send('and a cat', {loading: true, currentAgent: DEFAULT_ASSISTANT,
                                    lastMessageSentAtRef: {current: Date.now() - 3000}});

    expect(page.queued).toEqual([]);
    expect(page.goesOn).toBe(true);
  });

  test('to the default assistant goes at once when no answer is coming', () => {
    const page = send('and a cat', {currentAgent: DEFAULT_ASSISTANT,
                                    lastMessageSentAtRef: {current: Date.now() - 1000}});

    expect(page.goesOn).toBe(true);
  });

  test('still waits while the local engine is booting', () => {
    const page = send('and a cat', {engineReady: false, chatMountAtRef: {current: Date.now()}});

    expect(page.goesOn).toBe(false);
    expect(page.queued.map((m) => m.text)).toEqual(['and a cat']);
  });

  test('still waits while the agent list is loading', () => {
    const page = send('and a cat', {agentsLoading: true});

    expect(page.goesOn).toBe(false);
    expect(page.queued.map((m) => m.text)).toEqual(['and a cat']);
  });
});
