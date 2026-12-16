/* eslint-disable */
/**
 * #205: each agent keeps its own chat across a switch from the agent list.
 *
 * Live on build #38, 9 Dec 17:50-17:57 IST: Quick Lesson (365) -> All Agents -> Einstein ->
 * All Agents -> Quick Lesson showed every chat under the WRONG agent, one switch behind (clip
 * 20261209T122245Z_b38_205_switch_back_FAIL_wrong_chat.mp4).  The page's /conversation rows show
 * the write: 17:50:44 Einstein's sky-blue exchange saved as agent_365, 17:51:36 Quick Lesson's
 * rainbow lesson saved as agent_1796072370280, each about 3 s after the switch's own two saves.
 *
 * Why: a pick from the list (handleButtonClick) set the new agent and its URL but left
 * active_agent_id naming the agent before it.  The URL change hands the page a new agentData
 * (Agent.js reads the list for the URL), so the agent read runs again in full, and its restore
 * chose the agent active_agent_id names: the old one.  The URL effect then saw an open agent that
 * was not the URL's and saved the chat on screen, the new agent's, under the old agent's id.
 *
 * Demopage is too large to render, so the three pieces are cut out of Demopage.js and run as
 * written.  Red by reading on unchanged code: handleButtonClick writes no active_agent_id, so the
 * restore picks Quick Lesson and the URL effect saves Einstein's chat under 365.
 */
import fs from 'fs';
import path from 'path';
import {matchAgentBySlug, agentPath} from '../../utils/agentSlug';
import {agentKey} from '../../utils/agentMediaMode';

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

// handleButtonClick up to its own closing line (as twoAgentsOneName cuts it).
const SWITCHER = `${cut('  const handleButtonClick = (chat) => {', '\n  };\n')}\n  };`;
// The full agent read's choice of the agent to restore (fetchPrompts).
const RESTORE = cut("        const savedAgentId = localStorage.getItem('active_agent_id');",
  '        const knownLocally = ');
// The URL effect's body.
const URL_EFFECT = cut('    if (agentName) {', '\n  }, [allAgents, agentName');
// The full agent read's whole choice of the open agent: restore, its chat's ghost, the default.
const READ_CHOICE = cut("        const savedAgentId = localStorage.getItem('active_agent_id');",
  '        // The agent is chosen: release queued sends now');
// The save at the end of a turn (handleSend, after the /chat answer).
const TURN_END_SAVE = cut('            // Auto-save after each response (survives force-quit)',
  '            setLoading(false);');

const QUICK_LESSON = {prompt_id: 365, name: 'Quick Lesson', type: 'local'};
const EINSTEIN = {prompt_id: 1796072370280, name: 'Einstein', type: 'local'};
const LIST = [QUICK_LESSON, EINSTEIN];
const QL_CHAT = [{type: 'user', content: 'Teach me about rainbows.'},
  {type: 'assistant', content: '# Quick Lesson: Rainbows'}];
const EINSTEIN_CHAT = [{type: 'user', content: 'In three short sentences, why is the sky blue?'},
  {type: 'assistant', content: 'The sky appears blue because sunlight is made of all colors.'}];

function run(code, scope) {
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  return new Function(...names, code)(...names.map((n) => scope[n]));
}

const noop = () => {};

// The page open on `open` with `chat` on screen; `saves` records every save as [agent id, chat].
function chatPage(open, chat) {
  const p = {open, chat, urls: [], saves: [], urlSeenRef: {current: null}};
  p.base = () => ({
    currentAgent: p.open,
    messages: p.chat,
    logger: {log: noop},
    saveMessagesToStorage: (messages, id) => { p.saves.push([String(id), messages]); },
    isGlobalSetupCard: () => false,
    setMessages: noop,
    setCurrentAgent: (v) => { p.open = typeof v === 'function' ? v(p.open) : v; },
    setUploadedImage: noop, // the last agent's picture closes with its chat (#19)
    setTimeout: () => 0,
    loadMessagesFromStorage: () => [],
    forgetServerHistory: () => {}, // an open reads the server, not the cache (rv_278 C1)
    withOpenChatAsks: (m) => m,
    mergeCarriedSetupCards: (m) => m,
    askStatesRef: {current: {}},
  });
  // A pick from the page's agent list (the All Agents overlay and the sidebar call this).
  p.pick = (agent) => run(`${SWITCHER}\nreturn handleButtonClick;`, {
    ...p.base(), stopLiveAvatar: noop, setIsOpen: noop, agentPath, agentKey,
    navigate: (url) => { p.urls.push(url); },
  })(agent);
  // The full agent read that the URL's new agentData starts: the agent it restores.
  p.restored = () => run(`${RESTORE}\nreturn allAgents.find(isSavedAgent);`, {allAgents: LIST});
  // The URL effect, once the read has set the list, with `open` the agent then open.
  p.urlEffect = (open, chat) => {
    const u = new URL(p.urls[p.urls.length - 1], 'http://nunba.local');
    run(URL_EFFECT, {
      ...p.base(), currentAgent: open, messages: chat,
      agentName: decodeURIComponent(u.pathname.split('/')[2]), location: {search: u.search},
      allAgents: LIST, items: [], matchAgentBySlug, urlSeenRef: p.urlSeenRef,
    });
  };
  return p;
}

describe('a pick from the agent list keeps each agent its own chat (#205)', () => {
  beforeEach(() => {
    window.localStorage.clear();
    // Quick Lesson was opened by its URL (the URL effect wrote it).
    window.localStorage.setItem('active_agent_id', String(QUICK_LESSON.prompt_id));
  });

  test('the agent read that follows restores the picked agent, not the one before it', () => {
    const p = chatPage(QUICK_LESSON, QL_CHAT);
    p.pick(EINSTEIN);
    expect(p.urls).toEqual(['/agents/einstein?id=1796072370280']);
    expect(p.restored().prompt_id).toBe(EINSTEIN.prompt_id);
  });

  test("Einstein's chat is never saved as Quick Lesson's (the 17:50:44 write)", () => {
    const p = chatPage(QUICK_LESSON, QL_CHAT);
    p.pick(EINSTEIN);
    // The switch's own save: Quick Lesson's chat under its own id.
    expect(p.saves).toEqual([['365', QL_CHAT]]);
    // Einstein's chat is on screen when the read restores an agent and the URL effect runs.
    p.urlEffect(p.restored(), EINSTEIN_CHAT);
    expect(p.saves.filter(([id, chat]) => id === '365' && chat === EINSTEIN_CHAT)).toEqual([]);
    expect(p.saves).toEqual([['365', QL_CHAT]]);
  });

  test('and back: Quick Lesson\'s chat is never saved as Einstein\'s (the 17:51:36 write)', () => {
    const p = chatPage(QUICK_LESSON, QL_CHAT);
    p.pick(EINSTEIN);
    p.urlEffect(p.restored(), EINSTEIN_CHAT); // live, this switch wrote Einstein's id at 17:50:44
    p.open = EINSTEIN;
    p.chat = EINSTEIN_CHAT;
    p.pick(QUICK_LESSON);
    p.urlEffect(p.restored(), QL_CHAT);
    expect(p.saves).toEqual([['365', QL_CHAT], ['1796072370280', EINSTEIN_CHAT]]);
  });

  test('a click on the agent already open changes nothing', () => {
    const p = chatPage(QUICK_LESSON, QL_CHAT);
    p.pick(QUICK_LESSON);
    expect(window.localStorage.getItem('active_agent_id')).toBe('365');
    expect(p.saves).toEqual([]);
    expect(p.urls).toEqual([]);
  });
});

// rv_O205 path 1: a turn's end saved the chat on screen under the turn's agent, and the turn runs
// for as long as its answer takes (Quick Lesson's took 26 s on #38).  Red by reading on unchanged
// code: the person opened Quick Lesson while Einstein answered, and Quick Lesson's chat was saved
// as Einstein's.
describe("a turn's end saves only its own agent's chat (#205 review)", () => {
  function turnEnd(turnAgent, openAtEnd, screen) {
    const saves = [];
    run(TURN_END_SAVE, {
      turnAgent, currentAgentRef: {current: openAtEnd}, messagesRef: {current: screen},
      saveMessagesToStorage: (messages, id) => { saves.push([String(id), messages]); },
      setTimeout: (fn) => fn(),
    });
    return saves;
  }

  test('Quick Lesson opened while Einstein answered: nothing is saved as Einstein\'s', () => {
    expect(turnEnd(EINSTEIN, QUICK_LESSON, QL_CHAT)).toEqual([]);
  });

  test('Einstein still open: his chat is saved under his id, as before', () => {
    expect(turnEnd(EINSTEIN, EINSTEIN, EINSTEIN_CHAT)).toEqual([['1796072370280', EINSTEIN_CHAT]]);
  });
});

// #238 (rv_O205 path 4), live on #38, 9 Dec (walk38): Create Agent "Sky Helper" (prompt
// 1796819362956) from Quick Lesson's page at 17:59:20; the page re-read its agents at 18:00:24
// (Quick Lesson's avatar warmed), and the typed answer to Sky Helper's create question went to
// Quick Lesson (agent_id=365, msg_1796819467532_qin3l5, 18:01:07).  An agent being made is in no
// list and the URL still names the agent it was made from.  So the full read's restore did not
// find it and opened another agent (its chat's ghost, or the default), and the URL effect, run by
// any read of the list, opened the URL's agent: Quick Lesson.
// Red by reading on unchanged code: the read replaces the agent being made, and a list read
// switches the page back to Quick Lesson.
describe('an agent being made stays open until the person opens another (#238)', () => {
  const MAKING = {id: '1796819362956', prompt_id: 1796819362956, name: 'Sky Helper', type: 'local',
    _isLocal: true, create_agent: true, agent_status: 'Creation Mode'};
  const MAKING_CHAT = [{type: 'assistant', content: "Let's create a new agent!"}];

  beforeEach(() => window.localStorage.clear());

  test('the full agent read keeps it open: no restore, no ghost, no default', async () => {
    window.localStorage.setItem('active_agent_id', String(MAKING.prompt_id)); // Create wrote it
    // The turn-end save of its first create turn: its chat is stored, so a ghost could be made.
    window.localStorage.setItem(`chat_messages_${MAKING.prompt_id}`,
      JSON.stringify({messages: MAKING_CHAT, agentName: 'Sky Helper'}));
    const opened = [];
    // eslint-disable-next-line no-new-func
    await new Function('allAgents', 'mergeSyncedAgents', 'logger', 'setAllAgents', 'currentAgentRef',
      'setCurrentAgent', 'loadMessagesFromStorage', 'setMessages', 'mergeRestoredMessages',
      'settleLlmSetupCards', `return (async () => {\n${READ_CHOICE}\n})();`)(
      LIST.map((a) => ({...a})), async () => {}, {log: noop}, noop, {current: MAKING},
      (a) => { opened.push(a); }, () => [], noop, (s) => s, (m) => m);
    expect(opened).toEqual([]);
    expect(window.localStorage.getItem('active_agent_id')).toBe(String(MAKING.prompt_id));
  });

  function makingFromQuickLesson() {
    const p = chatPage(QUICK_LESSON, QL_CHAT);
    p.urls.push(agentPath(QUICK_LESSON));
    p.urlEffect(QUICK_LESSON, QL_CHAT); // Quick Lesson open by its URL
    p.open = MAKING; // Create: the new agent is open; the URL is still Quick Lesson's
    return p;
  }

  test('a list read on the same URL leaves the agent being made open', () => {
    const p = makingFromQuickLesson();
    p.urlEffect(MAKING, MAKING_CHAT);
    expect(p.open).toBe(MAKING);
    expect(p.saves).toEqual([]);
  });

  test('opening another agent by its URL still switches, saving the new agent\'s chat as its own',
    () => {
      const p = makingFromQuickLesson();
      p.urls.push(agentPath(EINSTEIN));
      p.urlEffect(MAKING, MAKING_CHAT);
      expect(p.open).toBe(EINSTEIN);
      expect(p.saves).toEqual([[String(MAKING.prompt_id), MAKING_CHAT]]);
    });
});
