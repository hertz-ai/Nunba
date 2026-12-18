/**
 * An agent's picture shows on the desktop chat page, whichever way its message came.
 *
 * Measured on the installed build #52 (2026-12-16), the real page in Chrome with HARTOS's own
 * envelope: a receipt an agent pushed never showed (Text, Audio Only, Video Mode), and one on a
 * /chat reply never did either.  The words showed each time.  Three causes:
 *   - a push with words and no voice left handleDataReceived before its picture was read;
 *   - a /chat reply's files (`media`) were read nowhere;
 *   - in Text Mode the column kept the picture's room (the chat shrank to a 180 px strip) and the
 *     viewer was not drawn in it.
 * And a picture left open stayed over the next agent's chat.
 * Only a push that brought its own voice link showed one, in the viewer a book page uses.  Owner
 * ruling 2026-10-25: an agent's picture shows there, "the same exact way we used t show earlier".
 *
 * Demopage cannot be mounted here: its push handler, its four /chat reply branches, its agent
 * switch and its media column are cut out of its source and run as written.  A name the test does not give is a stub.
 */
import * as chatBubble from '../../constants/chatBubble';
import PdfViewer from '../../pages/chat/PdfViewer';
import {agentKey} from '../../utils/agentMediaMode';
import {matchAgentBySlug, agentPath} from '../../utils/agentSlug';

import {transformSync} from '@babel/core';
import {render, screen, cleanup} from '@testing-library/react';
import React from 'react';

import fs from 'fs';
import path from 'path';


jest.mock('react-pdf', () => ({Document: () => null, Page: () => null}));

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

// Runs page code with the names in `given`; every other name that is no global is a stub that does
// nothing.  (Sloppy code in `new Function` may use `with`; the page's own code is untouched.)
function run(code, given) {
  const scope = new Proxy(given, {
    has: (names, name) => typeof name === 'string' && (name in names || !(name in globalThis)),
    get: (names, name) => {
      if (typeof name === 'symbol') return undefined; // `with` asks for Symbol.unscopables
      return name in names ? names[name] : () => {};
    },
  });
  // eslint-disable-next-line no-new-func
  return new Function('scope', `with (scope) { ${code} }`)(scope);
}

const PUSH_HANDLER = `${cut('  const handleDataReceived = useCallback((data) => {', '\n  }, []);')}\n  }, []);`;
// A pick from the agent list (as twoAgentsOneName cuts it).
const SWITCHER = `${cut('  const handleButtonClick = (chat) => {', '\n  };\n')}\n  };`;
// A switch the URL makes (a notice's Open, the floating window's Open, a navigate card, Back),
// and Create Agent (as demopageSwitchKeepsEachChat and createFormMakesTheAgentHere cut them).
const URL_EFFECT = cut('    if (agentName) {', '\n  }, [allAgents, agentName');
const CREATE = cut('  const handleCreateAgentClick = (seed) => {', '  const handleAgentSelect = (agent) => {');
// Each place the page reads a /chat answer: handleSend, a creation step the page sends itself, the
// new agent's first task, and a plan run.
const REPLIES = {
  'a typed or spoken turn': ['localResult',
    cut('            const resultData = localResult || {};', '            // Auto-save after each response')],
  'a creation step': ['contResult',
    cut('        const contData = contResult || {};', '        if (contData.agent_status) {')],
  "the new agent's first task": ['execResult',
    cut('                  const execData = execResult || {};', '                  // Clean up autonomous state')],
  'a plan run': ['result',
    cut('      const resultData = result?.data || result || {};', '      // Track agent status from execution response')],
};
const MEDIA_COLUMN = cut(
  '            <div\n              className={`${\n                !uploadedImage && !uploadedPdf && window.innerWidth > 768',
  '            {/* Chat column');

const WORDS = 'Here is the receipt for Meena: total 12000, advance 5000, balance 7,000.';
const PICTURE = '/uploads/receipts/receipt_R20261216-122500_0a1b2c3d4e5f.png';
const TURN = 'msg_1797403308246_h94r';
const RECEIPT = {kind: 'image', url: PICTURE, mime: 'image/png', xid: 'a'.repeat(64)};
const REEL = {kind: 'video', url: '/uploads/reels/r1.mp4', mime: 'video/mp4', xid: 'b'.repeat(64)};

// One chat page: what its picture viewer is told to show, and its messages.
function page({mode = 'audio', shown = []} = {}) {
  const p = {
    picture: null,
    messages: shown.slice(),
    get said() { return this.messages.filter((m) => m.type === 'assistant').map((m) => m.content); },
  };
  const ref = (current) => ({current});
  const given = {
    ...chatBubble,
    useCallback: (fn) => fn,
    safeParsePayload: (raw) => raw,
    setUploadedImage: (v) => { p.picture = typeof v === 'function' ? v(p.picture) : v; },
    setMessages: (v) => { p.messages = typeof v === 'function' ? v(p.messages) : v; },
    isTextModeRef: ref(mode === 'text'), waitingTextRef: ref(null),
    thinkingStartTimeRef: ref(null), currentThinkingIdRef: ref(null),
    seenMsgIdsRef: ref(new Map()), requestIdRef: ref(TURN), takeHeardTurnRef: ref(() => {}),
    ttsEnabledRef: ref(false), ttsEnabled: false, mediaMode: mode,
    realtimeService: {connected: true}, logger: {log: () => {}, warn: () => {}},
    loadingRetryTimersRef: ref([]), loadingRetryRef: ref(0), announcedCapsRef: ref(new Set()),
    turnAgent: {prompt_id: 990019}, currentAgent: {prompt_id: 990019},
    currentAgentRef: ref({prompt_id: 990019}), contData: {}, promptId: 990019,
    msgId: TURN, contTurn: TURN, execTurn: TURN, planTurn: TURN, openMic: false,
  };
  const onPush = run(`${PUSH_HANDLER} return handleDataReceived;`, given);
  return Object.assign(p, {
    push: (extra) => onPush({request_id: TURN, text: [WORDS], prompt_id: 990019, served_by: 'local',
      msg_id: 'm1', ...extra}),
    reply: (which, answer) => {
      const [name, code] = REPLIES[which];
      run(code, {...given, [name]: {text: WORDS, source: 'langchain_local', ...answer}});
    },
    pick: (agent) => run(`${SWITCHER} return handleButtonClick;`,
      {...given, agentKey, messages: [], setTimeout: () => 0})(agent),
    // The page's URL now names `agent`, the agent open still being the one before.
    goTo: (agent) => {
      const u = new URL(agentPath(agent), 'http://nunba.local');
      run(URL_EFFECT, {...given, messages: [], setTimeout: () => 0, localStorage: {setItem: () => {}},
        agentName: decodeURIComponent(u.pathname.split('/')[2]), location: {search: u.search},
        allAgents: [given.currentAgent, agent], items: [], matchAgentBySlug,
        urlSeenRef: {current: null}});
    },
    create: () => run(`${CREATE}\nreturn handleCreateAgentClick;`, {...given, messages: [],
      isAuthenticated: true, isGuestMode: true, setTimeout: () => 0,
      localStorage: {setItem: () => {}}})({type: 'click'}),
  });
}

describe("a push's picture", () => {
  test.each([
    ['Text Mode', 'text', {}],
    ['Audio Only, words with no voice link', 'audio', {}],
    ['Video Mode, words with no voice link', 'video', {}],
    ['words HARTOS speaks itself', 'audio', {voiced: true}],
    ['words with a voice link (the one that showed)', 'audio', {video_link: {aud_url: '/tts/audio/1.wav'}}],
    ['a picture with no words', 'audio', {text: ['']}],
  ])('%s', (_name, mode, extra) => {
    const desktop = page({mode});
    desktop.push({page_image_url: PICTURE, ...extra});
    expect(desktop.picture).toBe(PICTURE);
    expect(desktop.said).toEqual(extra.text ? [] : [WORDS]);
  });

  test('a message with none leaves the picture on screen alone', () => {
    const desktop = page();
    desktop.push({page_image_url: PICTURE});
    desktop.push({msg_id: 'm2', page_image_url: ''});
    expect(desktop.picture).toBe(PICTURE);
  });
});

describe("a /chat reply's picture", () => {
  test.each(Object.keys(REPLIES))('%s', (which) => {
    const desktop = page();
    desktop.reply(which, {media: [RECEIPT]});
    expect(desktop.picture).toBe(PICTURE);
    expect(desktop.said).toEqual([WORDS]);
  });

  test('its words were pushed already, so no second bubble: the picture still shows', () => {
    const desktop = page({shown: [{type: 'assistant', content: WORDS, requestId: `${TURN}-intermediate-1`}]});
    desktop.reply('a typed or spoken turn', {media: [RECEIPT]});
    expect(desktop.said).toEqual([WORDS]);
    expect(desktop.picture).toBe(PICTURE);
  });

  test('a reel is not a picture; a picture beside a reel is', () => {
    const desktop = page();
    desktop.reply('a typed or spoken turn', {media: [REEL]});
    expect(desktop.picture).toBeNull();
    desktop.reply('a typed or spoken turn', {media: [REEL, RECEIPT]});
    expect(desktop.picture).toBe(PICTURE);
  });

  test.each([[undefined], [null], ['a string'], [[null, {kind: 'image'}, {kind: 'image', url: 7}]]])(
    'media %p shows nothing and the words still do', (media) => {
      const desktop = page();
      desktop.reply('a typed or spoken turn', {media});
      expect(desktop.picture).toBeNull();
      expect(desktop.said).toEqual([WORDS]);
    });
});

test("a picture closes with its agent's chat: another agent's opens without it", () => {
  const desktop = page();
  desktop.push({page_image_url: PICTURE});
  desktop.pick({prompt_id: 990019, name: 'Receipt Probe'}); // the agent already open
  expect(desktop.picture).toBe(PICTURE);
  desktop.pick({prompt_id: 365, name: 'Quick Lesson'});
  expect(desktop.picture).toBeNull();
});

test('a switch the URL makes closes it too: Open on a notice, the floating window, a card, Back', () => {
  const desktop = page();
  desktop.push({page_image_url: PICTURE});
  desktop.goTo({prompt_id: 990019, name: 'Receipt Probe'}); // the URL names the agent already open
  expect(desktop.picture).toBe(PICTURE);
  desktop.goTo({prompt_id: 365, name: 'Quick Lesson'});
  expect(desktop.picture).toBeNull();
});

test('Create Agent closes it too: the new agent opens without the last one\'s picture', () => {
  const desktop = page();
  desktop.push({page_image_url: PICTURE});
  desktop.create();
  expect(desktop.picture).toBeNull();
});

describe('the viewer is drawn in every display mode', () => {
  const COLUMN = transformSync(`(${MEDIA_COLUMN})`, {
    configFile: false, babelrc: false,
    presets: [[require.resolve('@babel/preset-react'), {runtime: 'classic'}]],
  }).code.replace(/;\s*$/, '');

  const draw = (mode, uploadedImage) => render(run(`return (${COLUMN});`, {
    React, PdfViewer, VoiceVisualizer: () => null,
    isTextMode: mode === 'text', mediaMode: mode, uploadedImage, uploadedPdf: null,
    videoUrl: null, audioUrl: null, liveFace: null, codeContent: null, faceFillsColumn: false,
    handleImgError: () => {},
  }));

  afterEach(cleanup);

  test.each(['text', 'audio', 'video'])('%s: the picture, once', (mode) => {
    draw(mode, PICTURE);
    expect(screen.getAllByAltText('Content Image').map((img) => img.getAttribute('src'))).toEqual([PICTURE]);
  });

  test.each(['text', 'audio', 'video'])('%s: no picture, no viewer', (mode) => {
    draw(mode, null);
    expect(screen.queryByAltText('Content Image')).toBeNull();
  });
});
