/**
 * Demopage's chat-history code, RUN, not read: getChatStorageKey,
 * saveMessagesToStorage, readLocalMessages and loadMessagesFromStorage, the
 * agents-fetch restore that follows them, and isGlobalSetupCard.  Demopage is
 * too large to render in a unit test, so each piece's real text is cut out of
 * the page between the markers below and executed with the page's state
 * stubbed (the way __tests__/hooks/openMicAddressed.test.js runs the mic
 * handlers).  A changed handler changes what these tests see; a missing
 * marker fails loudly.
 *
 * The cases are the ones measured or reported on 2026-11-04:
 *   - a list of setup cards alone was saved over agent 54's chat;
 *   - the server copy (/conversation) merges back only while that agent is
 *     open;
 *   - an agent-list reload (sign-in, sign-out) before the next save put the
 *     restored history below today's chat, and the next save posted two old
 *     messages as a new row (review of fc660500);
 *   - two "next" turns in a row came back as one (review of fc660500).
 *
 * DEMOPAGE=<path> runs the same tests against another copy of Demopage.js.
 */
import { apiCache } from '../../services/apiCache';
import { chatApi } from '../../services/socialApi';
import { mergeRestoredMessages } from '../mergeRestoredMessages';
import { normalizeRestoredMessages } from '../normalizeRestoredMessages';
import { ASKED_WITHOUT_LOCAL_AI, forgetServerHistory, holdsAgentChat, isLlmAnswerCard, isSetupCard, restoreServerHistory, SERVER_HISTORY_LIMIT, settleLlmSetupCards } from '../serverChatHistory';

import axios from 'axios';

import fs from 'fs';
import path from 'path';

// The page reads an agent's rows with chatApi.getConversation, through the page's one cache
// (services/axiosFactory + apiCache); only the wire is stubbed (testSupport/axiosWire).
jest.mock('axios', () =>
  jest.requireActual('../../testSupport/axiosWire').wireAxios()
);

// Every test starts with no cached rows.
beforeEach(() => {
  apiCache.clearAll();
  jest.clearAllMocks();
});

const PAGE = process.env.DEMOPAGE || path.join(__dirname, '..', '..', 'pages', 'Demopage.js');
const SRC = fs.readFileSync(PAGE, 'utf8');

function cut(src, start, end, inclusive = false) {
  const a = src.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = src.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return src.slice(a, inclusive ? b + end.length : b);
}

const STORAGE_CODE = cut(SRC, 'const getChatStorageKey = (promptId) => {', 'const getVideoWidthforMobile = () => {');
const RESTORE_CODE = cut(
  SRC,
  'const savedMessages = loadMessagesFromStorage(savedAgent.prompt_id || savedAgent.id);',
  'setMessages((prev) => mergeRestoredMessages(savedMessages, settleLlmSetupCards(prev, {status: false})));',
  true,
);
const CARD_RULE_CODE = cut(SRC, 'function isGlobalSetupCard(message) {', '\n}', true);

const quiet = {log: () => {}, warn: () => {}, error: () => {}};

// The page as far as this code sees it: localStorage, fetch (its POSTs recorded), the
// rows GET at the wire (answered with `rows`, recorded as path and query), the message
// state, and the open agent.
function chatPage({rows = [], open = 54, userId = '10202'} = {}) {
  const store = new Map();
  const page = {state: [], posts: [], gets: [], rows, store};
  page.currentAgentRef = {current: {prompt_id: open, name: 'Personalised Learning'}};
  page.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => {
      store.set(k, String(v));
    },
  };
  page.setMessages = (update) => {
    page.state = typeof update === 'function' ? update(page.state) : update;
  };
  page.fetch = (url, init) => {
    page.posts.push(JSON.parse(init.body));
    return Promise.resolve({ok: true, json: () => Promise.resolve({})});
  };
  axios.get.mockImplementation((url) => {
    const u = new URL(url);
    page.gets.push(`${u.pathname}${u.search}`);
    return Promise.resolve({status: 200, data: page.rows});
  });
  // page.forgotten: the agents whose cached rows a save dropped.
  page.forgotten = [];
  const names = ['holdsAgentChat', 'restoreServerHistory', 'normalizeRestoredMessages', 'currentAgent',
    'currentAgentRef', 'effectiveUserId', 'localStorage', 'logger', 'console', 'fetch', 'setMessages',
    'settleLlmSetupCards', 'chatApi', 'forgetServerHistory'];
  // eslint-disable-next-line no-new-func
  const handlers = new Function(...names,
    `${STORAGE_CODE}\nreturn {saveMessagesToStorage, readLocalMessages, loadMessagesFromStorage};`,
  )(holdsAgentChat, restoreServerHistory, normalizeRestoredMessages, page.currentAgentRef.current,
    page.currentAgentRef, userId, page.localStorage, quiet, quiet, page.fetch, page.setMessages,
    settleLlmSetupCards, chatApi, (id) => {
      page.forgotten.push(id);
      forgetServerHistory(id);
    });
  Object.assign(page, handlers);
  // eslint-disable-next-line no-new-func
  const restore = new Function('loadMessagesFromStorage', 'savedAgent', 'setMessages', 'mergeRestoredMessages',
    'settleLlmSetupCards', RESTORE_CODE);
  page.agentsFetchRestore = (agent) =>
    restore(page.loadMessagesFromStorage, agent, page.setMessages, mergeRestoredMessages, settleLlmSetupCards);
  page.storeChat = (id, messages) => store.set(`chat_messages_${id}`, JSON.stringify({agentId: id, messages}));
  page.stored = (id) => (store.has(`chat_messages_${id}`) ? JSON.parse(store.get(`chat_messages_${id}`)).messages : null);
  // The server copy arrives on a later tick, as fetch does.
  page.settle = () => new Promise((resolve) => setTimeout(resolve, 0));
  return page;
}

const msg = (type, content, timestamp) => ({type, content, timestamp});
const row = (convId, createdDate, request, response) => ({
  conv_id: convId, created_date: createdDate, request, response, topic: 'agent_54', user_id: '10202',
});
const cards = () => [
  {type: 'setup_progress', jobType: 'tts_setup', steps: []},
  {type: 'llm_setup_card', content: 'No local AI setup found.', setupCard: {model_name: 'Qwen'}},
];
const chatText = (list) => list.filter((m) => m.type === 'user' || m.type === 'assistant').map((m) => m.content);

describe('saveMessagesToStorage, run', () => {
  test("setup cards alone are neither stored nor posted (2026-11-04 they replaced agent 54's chat)", () => {
    const page = chatPage();
    page.storeChat(54, [msg('user', 'hi', '2026-10-03T13:14:10.000Z'), msg('assistant', 'Hello!', '2026-10-03T13:14:11.000Z')]);
    page.saveMessagesToStorage(cards(), 54);
    expect(chatText(page.stored(54))).toEqual(['hi', 'Hello!']);
    expect(page.posts).toEqual([]);
  });

  test("a chat is stored and its last two entries posted to the agent's topic", () => {
    const page = chatPage();
    page.saveMessagesToStorage([msg('user', 'hi', '2026-11-04T04:30:00.000Z'), msg('assistant', 'Hello!', '2026-11-04T04:30:05.000Z')], 54);
    expect(chatText(page.stored(54))).toEqual(['hi', 'Hello!']);
    expect(page.posts).toEqual([{user_id: '10202', request: 'hi', response: 'Hello!', topic: 'agent_54'}]);
  });
});

describe('loadMessagesFromStorage and the agents-fetch restore, run', () => {
  const augustRows = [
    row(1, '2026-08-03T10:00:00+00:00', 'next', 'Page 2.'),
    row(2, '2026-08-03T10:01:00+00:00', 'next', 'Page 3.'),
  ];

  test('a stored list of setup cards gets the server copy back, in front of the cards', async () => {
    const page = chatPage({rows: augustRows});
    page.storeChat(54, cards());
    page.agentsFetchRestore({prompt_id: 54});
    await page.settle();
    expect(page.gets).toEqual([`/conversation?user_id=10202&topic=agent_54&limit=${SERVER_HISTORY_LIMIT}`]);
    expect(chatText(page.state)).toEqual(['next', 'Page 2.', 'next', 'Page 3.']);
    // The stored progress card comes back after the chat; a stored LLM setup card is stale and
    // is dropped (#45, owner 28 Nov: the live status check decides it again on every load).
    expect(page.state.slice(-1).every(isSetupCard)).toBe(true);
    expect(page.state.some((m) => m.type === 'llm_setup_card')).toBe(false);
  });

  test('a /chat answer on screen and its stored line restore as one line (review rv_card1 P5a)', async () => {
    // A sign-in re-runs this restore after a save: storage holds the settled line, the screen the
    // card; merged as they were, the answer showed twice and the card fell below the reply.
    const page = chatPage();
    const at = '2026-11-27T06:26:19.259Z';
    const q = msg('user', 'hello?', '2026-11-27T06:26:10.000Z');
    page.storeChat(54, [q, {type: 'system', content: ASKED_WITHOUT_LOCAL_AI, timestamp: at}]);
    page.state = [q, {type: 'llm_setup_card', content: 'Setting up Qwen... Click below to start.',
                      timestamp: at, setupCard: {model_type: 'llm', model_name: 'Qwen'}}];
    page.agentsFetchRestore({prompt_id: 54});
    await page.settle();
    expect(page.state.map((m) => m.type)).toEqual(['user', 'system']);
  });

  test('a message sent before the agent list returned stays, after the stored chat', async () => {
    const page = chatPage();
    page.storeChat(54, [msg('user', 'old q', '2026-11-03T09:00:00.000Z'), msg('assistant', 'old a', '2026-11-03T09:00:05.000Z')]);
    page.state = [msg('user', 'hey', '2026-11-04T10:00:00.000Z')];
    page.agentsFetchRestore({prompt_id: 54});
    await page.settle();
    expect(chatText(page.state)).toEqual(['old q', 'old a', 'hey']);
  });

  test('the server copy is left out when another agent is open by the time it arrives', async () => {
    const page = chatPage({rows: augustRows, open: 99});
    page.storeChat(54, cards());
    page.agentsFetchRestore({prompt_id: 54});
    await page.settle();
    expect(chatText(page.state)).toEqual([]);
  });

  test("an agent-list reload before the next save keeps the history in front of today's chat", async () => {
    const page = chatPage({rows: augustRows});
    page.storeChat(54, [msg('user', 'today q', '2026-11-04T04:30:00.000Z'), msg('assistant', 'today a', '2026-11-04T04:30:05.000Z')]);
    page.agentsFetchRestore({prompt_id: 54});
    await page.settle();
    page.agentsFetchRestore({prompt_id: 54}); // a sign-in or sign-out reloads the agent list
    await page.settle();
    expect(chatText(page.state)).toEqual(['next', 'Page 2.', 'next', 'Page 3.', 'today q', 'today a']);

    page.saveMessagesToStorage(page.state, 54);
    const post = page.posts[page.posts.length - 1];
    expect([post.request, post.response]).toEqual(['today q', 'today a']);
    expect(chatText(page.stored(54))).toEqual(['next', 'Page 2.', 'next', 'Page 3.', 'today q', 'today a']);
  });
});

describe('isGlobalSetupCard, run', () => {
  // eslint-disable-next-line no-new-func
  const isGlobalSetupCard = new Function('isSetupCard', 'isLlmAnswerCard',
    `${CARD_RULE_CODE}\nreturn isGlobalSetupCard;`)(isSetupCard, isLlmAnswerCard);

  test('an agent switch carries live setup cards and nothing else', () => {
    expect(isGlobalSetupCard({type: 'setup_progress'})).toBe(true);
    expect(isGlobalSetupCard({type: 'llm_setup_card'})).toBe(true);
    expect(isGlobalSetupCard({type: 'setup_progress', dismissed: true})).toBe(false);
    expect(isGlobalSetupCard({type: 'assistant', content: 'setup_progress'})).toBe(false);
  });

  test('a /chat answer card stays with the agent whose question it answered', () => {
    // Review of #45: carried, it was settled into the next agent's stored history.
    expect(isGlobalSetupCard({type: 'llm_setup_card',
                              setupCard: {model_type: 'llm', model_name: 'Qwen3.5-2B VL'}})).toBe(false);
  });
});

// Owner 2026-12-13: "understand why we need redudant calls".  Measured that day: one agent
// switch read /conversation 2-5 times.  A save that repeats the newest row is kept once by its
// one writer, POST /conversation (tests/test_db_routes.py TestConversationSavedOnce).
describe('one switch, one read, run', () => {
  const chat = [msg('user', 'hi', '2026-12-13T06:00:00.000Z'), msg('assistant', 'Hello!', '2026-12-13T06:00:05.000Z')];
  const august = [row(1, '2026-08-03T10:00:00+00:00', 'next', 'Page 2.')];

  test('the three loads of one switch share one request', async () => {
    const page = chatPage({rows: august});
    page.storeChat(54, cards());
    page.loadMessagesFromStorage(54); // handleButtonClick
    page.loadMessagesFromStorage(54); // the URL effect
    page.agentsFetchRestore({prompt_id: 54}); // the agents read
    await page.settle();
    expect(page.gets).toEqual([`/conversation?user_id=10202&topic=agent_54&limit=${SERVER_HISTORY_LIMIT}`]);
    expect(chatText(page.state)).toEqual(['next', 'Page 2.']);
  });

  test('a switch back to an agent whose rows are cached still reads them once (rv_278 C1)', async () => {
    // The read is how HARTOS learns the agent was opened (#195 face).  The switch drops the
    // agent's cached rows first (forgetServerHistory in handleButtonClick and the URL effect);
    // its loads then share one read.
    const page = chatPage({rows: august});
    page.storeChat(54, cards());
    page.loadMessagesFromStorage(54); // the first open
    await page.settle();
    page.loadMessagesFromStorage(54); // a reload of the list: answered from the cache
    await page.settle();
    expect(page.gets).toHaveLength(1);
    forgetServerHistory(54); // the switch back
    page.loadMessagesFromStorage(54);
    page.agentsFetchRestore({prompt_id: 54});
    await page.settle();
    expect(page.gets).toHaveLength(2);
  });

  test("a save drops that agent's cached rows, so its next open reads them again", async () => {
    const page = chatPage({rows: august});
    page.storeChat(54, cards());
    page.loadMessagesFromStorage(54);
    await page.settle();
    page.saveMessagesToStorage(chat, 54);
    expect(page.forgotten).toEqual([54]);
    page.loadMessagesFromStorage(54);
    await page.settle();
    expect(page.gets).toHaveLength(2);
  });
});
