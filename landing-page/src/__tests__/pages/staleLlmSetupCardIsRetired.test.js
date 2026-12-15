/* eslint-disable */
/**
 * A setup card never outlives the failure it reported (owner 2026-11-28, seeing "Server failed
 * to start (Qwen3.5-4B VL (Recommended), GPU)" while that model served: "when a task uses the same
 * model at runtime, why show that card and confuse the user?").
 *
 * MEASURED read-only on the installed build (CDP, 28 Nov): the card was made 2026-10-29T22:09:40Z
 * and sat in seven agents' stored chats (chat_messages_342, 20, local_coder, 54, 49, 13,
 * 1793365100141); /api/llm/status answered setup_needed=false.
 *
 * Demopage is too large to render in a unit test, so its save, restore and engine-ready handlers
 * are cut out of Demopage.js and run as written, as createFormMakesTheAgentHere.test.js does.
 */
import fs from 'fs';
import path from 'path';
import { ASKED_WITHOUT_LOCAL_AI, holdsAgentChat, settleLlmSetupCards } from '../../utils/serverChatHistory';
import { normalizeRestoredMessages } from '../../utils/normalizeRestoredMessages';
import { mergeRestoredMessages } from '../../utils/mergeRestoredMessages';

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');

function cutPage(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

const SAVE = cutPage('  const saveMessagesToStorage = (messages, promptId, name) => {',
  '  // localStorage only — no network.');
const READ = cutPage('  const readLocalMessages = (promptId) => {', '  // The stored chat now,');
const SETTLE = cutPage('  const settleSetupCardsRef = useRef(false);', '  // ── Safety: force-drain a stuck queue ──');

// The month-old card a failed auto-setup left (Demopage's status check path).
const OLD_FAILURE = {type: 'llm_setup_card', timestamp: '2026-10-29T22:09:40.201Z',
  content: 'Server failed to start (Qwen3.5-4B VL (Recommended), GPU)',
  setupCard: {model_name: 'Qwen3.5-4B VL (Recommended)', model_index: 0, size_mb: 2765,
              gpu_mode: 'GPU', description: '256K context, vision+text'}};
// /chat's answer when no LLM was reachable (routes/chatbot_routes.py llm_info: a missing model).
const CHAT_ANSWER = {type: 'llm_setup_card', timestamp: '2026-11-27T06:26:19.259Z',
  content: 'Setting up Qwen3.5-2B VL... Click below to start.',
  setupCard: {model_type: 'llm', model_id: 'qwen35-2b', model_name: 'Qwen3.5-2B VL', size_mb: 1800,
              downloaded: true, action: 'load'}};
const Q = {type: 'user', content: 'hello?', status: 'sent', timestamp: '2026-11-27T06:26:10Z'};
const A = {type: 'assistant', content: 'Hi there', timestamp: '2026-11-28T10:00:00Z'};

function fakePage(stored = {}) {
  const page = {store: {...stored}, posts: [], messages: [], refs: []};
  const localStorage = {
    getItem: (k) => (k in page.store ? page.store[k] : null),
    setItem: (k, v) => { page.store[k] = String(v); },
  };
  const scope = {
    localStorage,
    getChatStorageKey: (id) => `chat_messages_${id}`,
    holdsAgentChat,
    settleLlmSetupCards,
    normalizeRestoredMessages,
    interruptedText: (e) => e,
    effectiveUserId: 10202,
    fetch: (url, opts) => { page.posts.push({url, body: JSON.parse(opts.body)}); return Promise.resolve(); },
    // The page's history-cache drop after a save (13 Dec).
    forgetServerHistory: () => {},
    logger: {log: () => {}},
    console: {error: () => {}},
    setMessages: (v) => { page.messages = typeof v === 'function' ? v(page.messages) : v; },
  };
  page.run = (code, extra = {}) => {
    const all = {...scope, ...extra};
    const names = Object.keys(all);
    // eslint-disable-next-line no-new-func
    return new Function(...names, code)(...names.map((n) => all[n]));
  };
  return page;
}

describe('settleLlmSetupCards', () => {
  test('a status card is dropped; a /chat answer stays as a line saying so, without the button', () => {
    const got = settleLlmSetupCards([A, OLD_FAILURE, Q, CHAT_ANSWER]);
    expect(got).toEqual([A, Q, {type: 'system', content: ASKED_WITHOUT_LOCAL_AI,
                                timestamp: CHAT_ANSWER.timestamp}]);
    // its own words pointed at the button it no longer has
    expect(ASKED_WITHOUT_LOCAL_AI).not.toMatch(/click/i);
  });

  test('a list with no LLM setup card comes back as the same list', () => {
    const list = [Q, A, {type: 'setup_progress', jobType: 'tts'}];
    expect(settleLlmSetupCards(list)).toBe(list);
    expect(settleLlmSetupCards(null)).toEqual([]);
  });

  test('one kind alone: status only keeps an answer card, answers only keeps a status card', () => {
    const list = [OLD_FAILURE, Q, CHAT_ANSWER];
    expect(settleLlmSetupCards(list, {answers: false})).toEqual([Q, CHAT_ANSWER]);
    expect(settleLlmSetupCards(list, {status: false}).map((m) => m.type))
      .toEqual(['llm_setup_card', 'user', 'system']);
    const answerOnly = [Q, CHAT_ANSWER];
    expect(settleLlmSetupCards(answerOnly, {answers: false})).toBe(answerOnly); // nothing to change
  });

  test('a stored line and the card on screen merge as one message (review rv_card1 P5a)', () => {
    // A sign-in or sign-out re-runs the restore after a save: storage holds the line, the screen
    // still the card.  Merged as they were, the answer showed twice.
    const stored = settleLlmSetupCards([Q, CHAT_ANSWER]);
    const merged = mergeRestoredMessages(stored, settleLlmSetupCards([Q, CHAT_ANSWER, A], {status: false}));
    expect(merged.map((m) => m.type)).toEqual(['user', 'system', 'assistant']);
  });

});

describe('a status card is checked against the server where it is made (review rv_card1 P1/P2)', () => {
  const IS_UP = cutPage('async function llmServerIsUp() {', '\nfunction isGlobalSetupCard');
  const isUpWith = (llmStatus) =>
    // eslint-disable-next-line no-new-func
    new Function('chatApi', `${IS_UP}\nreturn llmServerIsUp;`)({llmStatus});

  test('only a server that answers available:true counts as up', async () => {
    expect(await isUpWith(async () => ({available: true}))()).toBe(true);
    expect(await isUpWith(async () => ({available: false}))()).toBe(false);
    expect(await isUpWith(async () => ({}))()).toBe(false); // an odd answer: the card shows
    expect(await isUpWith(async () => { throw new Error('backend not up yet'); })()).toBe(false);
  });
});

describe('the page keeps no LLM setup card it stored', () => {
  test('a stored chat restores without the old failure card, the chat unchanged', () => {
    const page = fakePage({chat_messages_49: JSON.stringify({messages: [OLD_FAILURE, Q, CHAT_ANSWER, A]})});
    const restored = page.run(`${READ}\nreturn readLocalMessages;`)(49);
    expect(restored.map((m) => m.type)).toEqual(['user', 'system', 'assistant']);
    expect(restored.some((m) => m.type === 'llm_setup_card')).toBe(false);
    expect(restored[1].content).toBe(ASKED_WITHOUT_LOCAL_AI);
  });

  test('a save writes no LLM setup card to localStorage nor to the /conversation row', () => {
    const page = fakePage();
    page.run(`${SAVE}\nreturn saveMessagesToStorage;`)([Q, A, OLD_FAILURE], 49, 'Speech Therapy');
    const saved = JSON.parse(page.store.chat_messages_49).messages;
    expect(saved.map((m) => m.type)).toEqual(['user', 'assistant']);
    expect(page.posts).toHaveLength(1);
    expect(page.posts[0].body.response).toBe('Hi there'); // never the card's text
    expect(page.posts[0].body.request).toBe('hello?');
  });

  test('cards alone are still never saved over an agent chat', () => {
    const page = fakePage();
    page.run(`${SAVE}\nreturn saveMessagesToStorage;`)([OLD_FAILURE], 49, 'Speech Therapy');
    expect(page.store).toEqual({});
    expect(page.posts).toEqual([]);
  });

  test('a /chat answer card alone is never saved over an agent chat either', () => {
    // Review of #45: settled first, it became a plain line that passed the 2026-11-04 guard.
    const page = fakePage({chat_messages_49: JSON.stringify({messages: [Q, A]})});
    page.run(`${SAVE}\nreturn saveMessagesToStorage;`)([CHAT_ANSWER], 49, 'Speech Therapy');
    expect(JSON.parse(page.store.chat_messages_49).messages).toEqual([Q, A]);
    expect(page.posts).toEqual([]);
  });
});

describe('a local engine that became ready settles the cards on screen', () => {
  // The effect body, run with the page's refs and a useEffect that runs at once.
  function settleWith(page, refs) {
    let i = 0;
    const useRef = (init) => {
      if (refs.length <= i) refs.push({current: init});
      return refs[i++];
    };
    return (engineReady, isRequestInFlight) => {
      i = 0;
      page.run(SETTLE, {useRef, useEffect: (fn) => fn(), engineReady, isRequestInFlight,
                        messages: page.messages});
    };
  }

  test('turning ready drops the failure card, keeps a /chat answer as a line', () => {
    const page = fakePage();
    const refs = [];
    const render = settleWith(page, refs);
    page.messages = [Q, A];
    render(false, false); // the engine is not ready: a failure card is true and stays
    page.messages = [Q, A, OLD_FAILURE, Q, CHAT_ANSWER];
    render(false, false);
    expect(page.messages).toHaveLength(5);
    render(true, false); // ready now
    expect(page.messages.map((m) => m.type)).toEqual(['user', 'assistant', 'user', 'system']);
    expect(page.messages[3].content).toBe(ASKED_WITHOUT_LOCAL_AI);
  });

  test('not while a request is in flight: it waits for the request to end', () => {
    const page = fakePage();
    const refs = [];
    const render = settleWith(page, refs);
    render(false, false);
    page.messages = [Q, OLD_FAILURE];
    render(true, true);
    expect(page.messages).toHaveLength(2);
    render(true, false);
    expect(page.messages).toEqual([Q]);
  });

  test("the hook's optimistic first true settles nothing (a new install keeps its onboarding card)", () => {
    // Review of the follow-up: the hook starts at true and keeps it while its poll errors, so
    // "No local AI setup found" added in that window must stay; the source check decides it.
    const page = fakePage();
    const refs = [];
    const render = settleWith(page, refs);
    render(true, false);
    page.messages = [Q, OLD_FAILURE];
    render(true, false);
    expect(page.messages).toEqual([Q, OLD_FAILURE]);
  });

  test("a /chat answer added while the engine stays ready keeps its card (it is that turn's reply)", () => {
    const page = fakePage();
    const refs = [];
    const render = settleWith(page, refs);
    render(true, false);
    page.messages = [Q, CHAT_ANSWER];
    render(true, false);
    expect(page.messages).toEqual([Q, CHAT_ANSWER]);
  });
});
