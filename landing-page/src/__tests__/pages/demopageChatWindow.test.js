/**
 * The chat draws the newest CHAT_WINDOW (100) messages of the open agent, and
 * more as the reader scrolls up (owner 2026-12-13: "load the last 100 messages
 * chunk first folowed by the older on scrolling up just like whatsapp teams
 * etc but do not rtegress").  Measured that day: the whole history was drawn,
 * 19,020 DOM nodes and 3.4 s of long tasks for Speech Therapy's 1000 rows.
 *
 * Demopage's own chatWindowStart, cut from the page and run (the page is too
 * large to render here; cypress/e2e/agent-switch-history.cy.js clicks it).
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');
function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b + end.length);
}
const WINDOW_CONST = cut('const CHAT_WINDOW = ', ';');
const START_FN = cut('export function chatWindowStart(', '\n}\n').replace('export ', '');
// eslint-disable-next-line no-new-func
const {CHAT_WINDOW, chatWindowStart} = new Function(
  `${WINDOW_CONST}\n${START_FN}\nreturn {CHAT_WINDOW, chatWindowStart};`)();

const chat = (n, from = 0) => Array.from({length: n}, (_, i) => ({type: i % 2 ? 'assistant' : 'user',
  content: `m${from + i}`}));

describe('chatWindowStart', () => {
  test('the window is 100 messages', () => {
    expect(CHAT_WINDOW).toBe(100);
  });

  test('a chat of 100 or fewer is drawn whole, as before', () => {
    expect(chatWindowStart(chat(100), null, '54')).toBe(0);
    expect(chatWindowStart(chat(3), {anchor: null, start: 0, agent: '54'}, '54')).toBe(0);
  });

  test('an agent opened with 1000 messages draws its newest 100', () => {
    const list = chat(1000);
    expect(chatWindowStart(list, null, '54')).toBe(900);
    expect(chatWindowStart(list, {anchor: null, start: 0, agent: '54'}, '54')).toBe(900);
  });

  test('a new message at the end keeps the start, so no drawn row moves to another index', () => {
    const list = chat(300);
    const held = {anchor: list[200], start: 200, agent: '54'};
    expect(chatWindowStart([...list, {type: 'user', content: 'new'}], held, '54')).toBe(200);
  });

  test("older messages put in front (the server's copy) stay hidden behind the drawn part", () => {
    const list = chat(300, 200);
    const held = {anchor: list[200], start: 200, agent: '54'};
    const withOlder = [...chat(200, 0), ...list];
    expect(withOlder[chatWindowStart(withOlder, held, '54')]).toBe(list[200]);
  });

  test('another agent starts again at its newest 100', () => {
    const list = chat(500);
    const held = {anchor: list[0], start: 0, agent: '54'};
    expect(chatWindowStart(list, held, '99')).toBe(400);
  });

  test('a window grown by scrolling up keeps its start while the chat grows', () => {
    const list = chat(500);
    const held = {anchor: list[100], start: 100, agent: '54'};
    expect(chatWindowStart([...list, ...chat(5, 500)], held, '54')).toBe(100);
  });

  test('when the first drawn row itself changes (a card answered), the start stays', () => {
    const list = chat(300);
    const held = {anchor: list[200], start: 200, agent: '54'};
    const changed = list.map((m, i) => (i === 200 ? {...m, cardState: 'done'} : m));
    expect(chatWindowStart(changed, held, '54')).toBe(200);
  });
});
