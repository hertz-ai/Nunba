/* eslint-disable */
/**
 * #205: a chat is saved when the page's localStorage is full.
 *
 * MEASURED read-only on the installed build #37 (9 Dec, the app's own leveldb under
 * Documents/Nunba/webview_data): the page's localStorage held 10,484,252 of the browser's
 * 10,485,760 bytes (UTF-16 count).  Every save that grew a chat threw QuotaExceededError,
 * which saveMessagesToStorage caught and only logged, so the chat was lost:
 *   - Bedtime Story Narrator (359): three exchanges on 8 Dec 23:34-23:39 IST; the stored copy
 *     stayed the 2 Dec list (12 messages ending at the Draco story and two setup cards), which is
 *     what the reopened chat showed;
 *   - agents 362, 364 and 365, made on 8 Dec, had no stored chat at all.
 * setup_progress cards were 937,782 of the 2,136,819 characters of the stored chats measured
 * (the child agent's excluded), copied into every agent's chat.  Setup cards are system state,
 * never an agent's conversation (utils/serverChatHistory: isSetupCard, holdsAgentChat), and the
 * live ones ride along on screen (Demopage isGlobalSetupCard).  So a save that finds the store
 * full drops the setup cards from the OTHER agents' stored copies and tries once more.
 *
 * Demopage is too large to render, so its save is cut out and run as written
 * (staleLlmSetupCardIsRetired.test.js does the same).
 */
import fs from 'fs';
import path from 'path';
import { holdsAgentChat, isSetupCard, settleLlmSetupCards } from '../../utils/serverChatHistory';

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

// A browser-like store: a quota counted as the browser counts it (UTF-16, 2 bytes a character,
// keys and values), throwing the DOMException the browser throws when a write would pass it.
function quotaStore(quotaBytes, initial = {}) {
  const map = new Map(Object.entries(initial));
  const used = () => {
    let n = 0;
    map.forEach((v, k) => { n += 2 * (k.length + v.length); });
    return n;
  };
  return {
    map,
    used,
    get length() { return map.size; },
    key: (i) => Array.from(map.keys())[i] ?? null,
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      const s = String(v);
      const before = map.has(k) ? 2 * (k.length + map.get(k).length) : 0;
      const after = 2 * (k.length + s.length);
      if (after > before && used() - before + after > quotaBytes) {
        const e = new Error('The quota has been exceeded.');
        e.name = 'QuotaExceededError';
        throw e;
      }
      map.set(k, s);
    },
    removeItem: (k) => { map.delete(k); },
  };
}

function runSave(store, messages, promptId, name, extra = {}) {
  const posts = [];
  const errors = [];
  const scope = {
    localStorage: store,
    getChatStorageKey: (id) => `chat_messages_${id}`,
    holdsAgentChat,
    isSetupCard,
    settleLlmSetupCards,
    effectiveUserId: 10202,
    fetch: (url, opts) => { posts.push({url, body: JSON.parse(opts.body)}); return Promise.resolve(); },
    // The page's history-cache drop after a save (13 Dec).
    forgetServerHistory: () => {},
    logger: {log: () => {}, warn: () => {}},
    console: {error: (...a) => errors.push(a), warn: () => {}},
    ...extra,
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  new Function(...names, `${SAVE}\nreturn saveMessagesToStorage;`)(...names.map((n) => scope[n]))(
    messages, promptId, name);
  return {posts, errors};
}

const card = (jobType, n) => ({type: 'setup_progress', jobType, isComplete: true,
  steps: Array.from({length: n}, (_, i) => ({step: `step ${i}`, detail: 'x'.repeat(200)})),
  timestamp: '2026-06-23T14:27:17.339Z'});
const say = (type, content, t) => ({type, content, timestamp: t});

const OTHER_CHAT = [say('user', 'hello', '2026-12-02T10:00:00Z'),
  say('assistant', 'Hi! How can I help?', '2026-12-02T10:00:05Z'),
  card('tts_setup_kokoro', 40), card('llm_download', 40)];
const OLD_359 = [say('user', 'a story please', '2026-12-02T18:15:32Z'),
  say('assistant', 'Once, there was a little dragon named Draco...', '2026-12-02T18:16:45Z')];
const NEW_359 = [...OLD_359,
  say('user', 'Tell me about Luna the kitten', '2026-12-08T18:04:00Z'),
  say('assistant', 'Goodnight, little one. Luna the kitten curled up by the window... '.repeat(20),
    '2026-12-08T18:04:05Z')];

const stored = (store, id) => JSON.parse(store.getItem(`chat_messages_${id}`));

describe('a chat is saved when the page storage is full (#205)', () => {
  function fullStore() {
    const initial = {
      chat_messages_20: JSON.stringify({agentId: 20, messages: OTHER_CHAT}),
      chat_messages_359: JSON.stringify({agentId: 359, messages: OLD_359}),
    };
    // Full: exactly what it holds now, so any save that grows a chat passes the quota.
    let n = 0;
    Object.entries(initial).forEach(([k, v]) => { n += 2 * (k.length + v.length); });
    return quotaStore(n + 64, initial);
  }

  test('the grown chat is stored after the other chats lose their setup cards', () => {
    const store = fullStore();
    runSave(store, NEW_359, 359, 'Bedtime Story Narrator');
    expect(stored(store, 359).messages).toEqual(NEW_359);
    // The other agent's conversation is kept; only its setup cards are gone.
    expect(stored(store, 20).messages).toEqual(OTHER_CHAT.filter((m) => !isSetupCard(m)));
    expect(stored(store, 20).agentId).toBe(20);
  });

  test('the chat whose save failed is not the one pruned', () => {
    const withCards = [...NEW_359, card('tts_setup_piper', 2)];
    const store = fullStore();
    runSave(store, withCards, 359, 'Bedtime Story Narrator');
    expect(stored(store, 359).messages).toEqual(withCards);
  });

  test('the conversation row is still posted', () => {
    const store = fullStore();
    const {posts} = runSave(store, NEW_359, 359, 'Bedtime Story Narrator');
    expect(posts).toHaveLength(1);
    expect(posts[0].body.topic).toBe('agent_359');
  });

  test('with nothing to free, the old copy stays and the failure is logged', () => {
    const initial = {chat_messages_359: JSON.stringify({agentId: 359, messages: OLD_359})};
    const n = 2 * ('chat_messages_359'.length + initial.chat_messages_359.length);
    const store = quotaStore(n + 64, initial);
    const {errors} = runSave(store, NEW_359, 359, 'Bedtime Story Narrator');
    expect(stored(store, 359).messages).toEqual(OLD_359);
    expect(errors.length).toBeGreaterThan(0);
  });

  test('another storage failure prunes nothing', () => {
    const store = fullStore();
    const before = store.getItem('chat_messages_20');
    store.setItem = () => {
      const e = new Error('The operation is insecure.');
      e.name = 'SecurityError';
      throw e;
    };
    const {errors} = runSave(store, NEW_359, 359, 'Bedtime Story Narrator');
    expect(store.getItem('chat_messages_20')).toBe(before);
    expect(errors.length).toBeGreaterThan(0);
  });

  test('a stored copy that is not JSON is left as it is', () => {
    const store = fullStore();
    store.map.set('chat_messages_bad', '{not json');
    runSave(store, NEW_359, 359, 'Bedtime Story Narrator');
    expect(store.getItem('chat_messages_bad')).toBe('{not json');
    expect(stored(store, 359).messages).toEqual(NEW_359);
  });
});
