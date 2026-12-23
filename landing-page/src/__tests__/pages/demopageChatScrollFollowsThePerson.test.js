/**
 * The chat follows the person's own send always, and anything else only when
 * the reader was at the end (owner 2026-11-29: "scroll to last message shd
 * not interrupt a user held scroll").  The page's real scroll effects, cut
 * from Demopage.js and run in a rendered component, through a re-render
 * (rv_onemic M1: the listener detached after one re-render).  Adopted from
 * rv_onemic's probe (M3).
 */
import {act, render} from '@testing-library/react';
import React, {useEffect, useRef, useState} from 'react';

const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');
function cut(src, start, end) {
  const a = src.indexOf(start);
  if (a < 0) throw new Error(`marker not found: ${start}`);
  const b = src.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`end marker not found: ${end}`);
  return src.slice(a, b);
}
// ChatMessageList's own rule for the rows it draws above the conversation.
const LIST_SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'chat', 'ChatMessageList.js'), 'utf8')
  .replace(/\r\n/g, '\n');
// eslint-disable-next-line no-new-func
const drawnAbove = new Function(`return (${cut(LIST_SRC, 'export const drawnAbove = ', ';\n')
  .replace('export const drawnAbove = ', '')});`)();
// eslint-disable-next-line no-new-func
const helpers = new Function('window', 'drawnAbove', `${cut(SRC, 'export function chatScrollBox(endEl) {',
  '\n// Samples per captured mic frame').replace(/export /g, '')}
  return {chatScrollBox, boxAtEnd, followsNewMessages, chatEnd};`)(window, drawnAbove);
const effects = cut(SRC, '  const chatAtEndRef = useRef(true);', '  const scrollToBottom = (');
// eslint-disable-next-line no-new-func
const runEffects = new Function('useRef', 'useEffect', 'chatScrollBox', 'boxAtEnd', 'followsNewMessages',
  'chatEnd', 'messagesEndRef', 'messages', 'shouldScroll', 'setShouldScroll', 'scrollToBottom', 'probe',
  `${effects}\nprobe.chatAtEndRef = chatAtEndRef;`);

function Page({messages, tick, scrollToBottom, probe}) {
  const messagesEndRef = useRef(null);
  const [shouldScroll, setShouldScroll] = useState(false);
  runEffects(useRef, useEffect, helpers.chatScrollBox, helpers.boxAtEnd, helpers.followsNewMessages,
    helpers.chatEnd, messagesEndRef, messages, shouldScroll, setShouldScroll, scrollToBottom, probe);
  return (
    <div data-testid="box" style={{overflowY: 'auto'}}>
      {messages.map((m, i) => <div key={i}>{m.content}</div>)}
      <span>{tick}</span>
      <div ref={messagesEndRef} />
    </div>
  );
}

function sized(box) {
  Object.defineProperty(box, 'scrollHeight', {value: 2000, configurable: true});
  Object.defineProperty(box, 'clientHeight', {value: 600, configurable: true});
}

beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

const base = [{type: 'user', content: 'hi'}, {type: 'assistant', content: 'hello'}];

test('scrolled up BEFORE any re-render: a reply does not move the chat', () => {
  const probe = {};
  const scroll = jest.fn();
  const {getByTestId, rerender} = render(<Page messages={base} tick={0} scrollToBottom={scroll} probe={probe} />);
  act(() => { jest.advanceTimersByTime(60); });
  scroll.mockClear();
  const box = getByTestId('box');
  sized(box);
  box.scrollTop = 0;                         // the reader scrolls up
  act(() => { box.dispatchEvent(new Event('scroll')); });
  const atEndAfterScroll = probe.chatAtEndRef.current;
  rerender(<Page messages={[...base, {type: 'assistant', content: 'more'}]} tick={0} scrollToBottom={scroll} probe={probe} />);
  act(() => { jest.advanceTimersByTime(60); });
  expect(atEndAfterScroll).toBe(false);
  expect(scroll).not.toHaveBeenCalled();
});

test('scrolled up AFTER one re-render (e.g. a live-words update): a reply does not move the chat', () => {
  const probe = {};
  const scroll = jest.fn();
  const {getByTestId, rerender} = render(<Page messages={base} tick={0} scrollToBottom={scroll} probe={probe} />);
  act(() => { jest.advanceTimersByTime(60); });
  // Any re-render of the page that does not change messages (liveHeard, a toast...)
  rerender(<Page messages={base} tick={1} scrollToBottom={scroll} probe={probe} />);
  act(() => { jest.advanceTimersByTime(60); });
  scroll.mockClear();
  const box = getByTestId('box');
  sized(box);
  box.scrollTop = 0;                         // the reader scrolls up
  act(() => { box.dispatchEvent(new Event('scroll')); });
  const atEndAfterScroll = probe.chatAtEndRef.current;
  rerender(<Page messages={[...base, {type: 'assistant', content: 'more'}]} tick={1} scrollToBottom={scroll} probe={probe} />);
  act(() => { jest.advanceTimersByTime(60); });
  expect(atEndAfterScroll).toBe(false);
  expect(scroll).not.toHaveBeenCalled();
});

test("the person's own bubble always follows", () => {
  const probe = {};
  const scroll = jest.fn();
  const {getByTestId, rerender} = render(<Page messages={base} tick={0} scrollToBottom={scroll} probe={probe} />);
  act(() => { jest.advanceTimersByTime(60); });
  scroll.mockClear();
  const box = getByTestId('box');
  sized(box);
  box.scrollTop = 0;
  act(() => { box.dispatchEvent(new Event('scroll')); });
  rerender(<Page messages={[...base, {type: 'user', content: 'mine'}]} tick={0} scrollToBottom={scroll} probe={probe} />);
  act(() => { jest.advanceTimersByTime(60); });
  expect(scroll).toHaveBeenCalled();
});

// #82/#111, owner 2026-11-30: "opening or closing the thought process
// container is now scrolling for a unknown reason in nunba desktop".  The
// toggle writes isMainExpanded / a step's isExpanded into messages
// (ChatMessageList onToggleMain / onToggleIndividual).  Only a new row or a
// last row that grew moves the chat; a toggle never does.
describe('the chat follows only a new row or a grown last row (#82/#111)', () => {
  const thought = (open, stepOpen = false, steps = ['looked it up']) => ({
    type: 'thinking_container', id: 'thinking_container_r1', isMainExpanded: open, isCompleted: true,
    thinkingSteps: steps.map((content, i) => ({id: `s${i}`, content, isExpanded: stepOpen})),
  });
  const chat = (open, stepOpen) => [
    {type: 'user', content: 'hi'}, thought(open, stepOpen), {type: 'assistant', content: 'hello'},
  ];

  // Mounts at the end of the chat and clears the first load's follow.
  function mount(messages) {
    const probe = {};
    const scroll = jest.fn();
    const view = render(<Page messages={messages} tick={0} scrollToBottom={scroll} probe={probe} />);
    act(() => { jest.advanceTimersByTime(60); });
    scroll.mockClear();
    const show = (next) => {
      view.rerender(<Page messages={next} tick={0} scrollToBottom={scroll} probe={probe} />);
      act(() => { jest.advanceTimersByTime(60); });
    };
    const scrollUp = () => {
      const box = view.getByTestId('box');
      sized(box);
      box.scrollTop = 0;
      act(() => { box.dispatchEvent(new Event('scroll')); });
    };
    // The chat grew below the view and the reader did not scroll: no event.
    const grewBelow = () => {
      const box = view.getByTestId('box');
      sized(box);
      box.scrollTop = 0;
    };
    return {scroll, show, scrollUp, grewBelow, probe};
  }

  test('opening or closing an earlier thought process container does not move the chat', () => {
    const page = mount(chat(false));
    expect(page.probe.chatAtEndRef.current).toBe(true);   // the reader is at the end
    page.show(chat(true));                                 // open
    page.show(chat(false));                                // close
    page.show(chat(false, true));                          // open one step
    expect(page.scroll).not.toHaveBeenCalled();
  });

  test('toggling the newest row, a container still thinking, does not move the chat', () => {
    const base2 = [{type: 'user', content: 'hi'}];
    const page = mount([...base2, thought(false)]);
    page.show([...base2, thought(true)]);
    expect(page.scroll).not.toHaveBeenCalled();
  });

  test("a toggle under the person's own last message does not pull a reader who scrolled up", () => {
    const page = mount([...chat(false), {type: 'user', content: 'and then?'}]);
    page.scrollUp();
    page.show([...chat(true), {type: 'user', content: 'and then?'}]);
    expect(page.scroll).not.toHaveBeenCalled();
  });

  test('a new row follows when the reader is at the end', () => {
    const page = mount(chat(false));
    page.show([...chat(false), {type: 'assistant', content: 'more'}]);
    expect(page.scroll).toHaveBeenCalled();
  });

  test('the last row growing follows when the reader is at the end: a new thinking step, longer text', () => {
    const base2 = [{type: 'user', content: 'hi'}];
    const page = mount([...base2, thought(false)]);
    page.show([...base2, thought(false, false, ['looked it up', 'read page 3'])]);
    expect(page.scroll).toHaveBeenCalledTimes(1);
    page.show([...chat(false).slice(0, 2), {type: 'assistant', content: 'hel'}]);
    page.scroll.mockClear();
    page.show([...chat(false).slice(0, 2), {type: 'assistant', content: 'hello there'}]);
    expect(page.scroll).toHaveBeenCalledTimes(1);
  });

  test('the last row growing does not move a reader who scrolled up', () => {
    const page = mount([...chat(false).slice(0, 2), {type: 'assistant', content: 'hel'}]);
    page.scrollUp();
    page.show([...chat(false).slice(0, 2), {type: 'assistant', content: 'hello there'}]);
    expect(page.scroll).not.toHaveBeenCalled();
  });

  test('chatEnd: a toggle leaves the end as it was; a new row or a grown last row changes it', () => {
    const {chatEnd, followsNewMessages} = helpers;
    expect(chatEnd(chat(true, true))).toEqual(chatEnd(chat(false, false)));
    const asked = [{type: 'user', content: 'hi'}];
    expect(chatEnd([...asked, thought(true, true)])).toEqual(chatEnd([...asked, thought(false, false)]));
    const before = chatEnd(chat(false));
    const same = {lastType: 'assistant', shouldScroll: false, wasAtEnd: true, endBefore: before};
    expect(followsNewMessages({...same, endNow: chatEnd(chat(true))})).toBe(false);
    expect(followsNewMessages({...same, lastType: 'user', wasAtEnd: false, endNow: chatEnd(chat(true))}))
      .toBe(false);
    expect(followsNewMessages({...same, endNow: chatEnd([...chat(false), {type: 'assistant', content: 'x'}])}))
      .toBe(true);
    expect(followsNewMessages({...same,
      endNow: chatEnd([...chat(false).slice(0, 2), {type: 'assistant', content: 'hello there'}])})).toBe(true);
    // A caller that asks for a scroll (setShouldScroll(true)) still gets one.
    expect(followsNewMessages({...same, shouldScroll: true, endNow: before})).toBe(true);
  });

  // Review of the first fix: opening the trace of a reply still thinking
  // makes the chat taller, not the reader scroll, so the scroll listener
  // never learns they are no longer at the end.
  test('opening the container of a reply still thinking: its next step does not pull the reader down', () => {
    const asked = [{type: 'user', content: 'hi'}];
    const page = mount([...asked, thought(false)]);
    page.grewBelow();
    page.show([...asked, thought(true)]);
    expect(page.probe.chatAtEndRef.current).toBe(false);
    page.show([...asked, thought(true, false, ['looked it up', 'read page 3'])]);
    expect(page.scroll).not.toHaveBeenCalled();
  });

  // Review of the first fix: setup progress cards are drawn above the
  // conversation (ChatMessageList drawnAbove), even when one is the last row.
  const setupCard = {type: 'setup_progress', jobType: 'tts', steps: [{message: 'downloading'}]};

  test('a new thinking step under a setup card that came in later follows', () => {
    const asked = [{type: 'user', content: 'hi'}];
    const page = mount([...asked, thought(false), setupCard]);
    page.show([...asked, thought(false, false, ['looked it up', 'read page 3']), setupCard]);
    expect(page.scroll).toHaveBeenCalledTimes(1);
  });

  test('chatEnd skips setup cards: they are drawn above the conversation', () => {
    const asked = [{type: 'user', content: 'hi'}];
    expect(helpers.chatEnd([...asked, thought(false), setupCard]))
      .toEqual(helpers.chatEnd([...asked, thought(false)]));
  });
});

// Review rv_demo3 of 322ed6fc: the two writers (updateMessageStatus, the
// inline card handler) no longer decide the follow themselves; their two facts
// live in chatEnd: a failed/retrying line under the last row counts one, and an
// open card counts one (a put-off card reopened in place grows the end).
describe('chatEnd counts the end the person sees without text (#82/#111, rv_demo3)', () => {
  const own = {type: 'user', content: 'hi', messageId: 'm1', status: 'sending'};
  const reply = {type: 'assistant', content: 'hello'};
  const card = (extra) => ({type: 'agent_ui', component: {msg_id: 'c1'}, ...extra});
  const grew = (before, now) => helpers.followsNewMessages({
    lastType: now[now.length - 1].type, shouldScroll: false, wasAtEnd: true,
    endBefore: helpers.chatEnd(before), endNow: helpers.chatEnd(now)});

  test("a failed or retrying line under the person's own last message follows, once as it appears", () => {
    const failed = {...own, status: 'failed', error: 'Not sent'};
    const retrying = {...own, status: 'retrying', error: 'Retrying in 3s'};
    expect(grew([reply, own], [reply, retrying])).toBe(true);
    // the countdown ticks and the switch between retrying and failed leave the end as it was
    expect(grew([reply, retrying], [reply, {...retrying, error: 'Retrying in 2s'}])).toBe(false);
    expect(grew([reply, retrying], [reply, failed])).toBe(false);
    // and a scrolled-up reader is still followed for their own message only (the row rule)
    expect(helpers.followsNewMessages({lastType: 'user', shouldScroll: false, wasAtEnd: false,
      endBefore: helpers.chatEnd([reply, own]), endNow: helpers.chatEnd([reply, failed])})).toBe(true);
  });

  test('a status on an earlier message does not move the chat', () => {
    expect(grew([own, reply], [{...own, status: 'failed'}, reply])).toBe(false);
  });

  test('a put-off card reopened in place as the last row follows a reader at the end', () => {
    expect(grew([own, card({cardState: 'put_off'})], [own, card()])).toBe(true);
  });

  test('the same card reopened while the reader has scrolled up does not move the chat', () => {
    expect(helpers.followsNewMessages({lastType: 'agent_ui', shouldScroll: false, wasAtEnd: false,
      endBefore: helpers.chatEnd([own, card({cardState: 'put_off'})]),
      endNow: helpers.chatEnd([own, card()])})).toBe(false);
  });

  test('a card still open, sent again on the next look, leaves the end as it was', () => {
    expect(grew([own, card()], [own, card()])).toBe(false);
  });
});

// #200, owner 2026-12-08: "after an agent is selected it usually scrolls to
// bottom immediately this is another regression after some ui changes".
// Opening an agent clears the chat to the carried setup cards (no rows), then
// loads its history; the server copy may fill an empty chat later.  The chat
// filling from no rows lands on the latest message at once ('auto'), wherever
// the view sat over the setup cards.
describe('opening an agent lands on its latest message (#200)', () => {
  const setupCard = {type: 'setup_progress', jobType: 'tts', steps: [{message: 'downloading'}]};
  const agentA = [{type: 'user', content: 'hi A'}, {type: 'assistant', content: 'hello from A'}];
  const agentB = [{type: 'user', content: 'hi B'}, {type: 'assistant', content: 'hello from B'},
    {type: 'assistant', content: 'the latest from B'}];

  function opened() {
    const probe = {};
    const scroll = jest.fn();
    const view = render(<Page messages={agentA} tick={0} scrollToBottom={scroll} probe={probe} />);
    act(() => { jest.advanceTimersByTime(60); });
    const show = (next) => {
      view.rerender(<Page messages={next} tick={0} scrollToBottom={scroll} probe={probe} />);
      act(() => { jest.advanceTimersByTime(60); });
    };
    const scrollUp = () => {
      const box = view.getByTestId('box');
      sized(box);
      box.scrollTop = 0;
      act(() => { box.dispatchEvent(new Event('scroll')); });
    };
    show([setupCard]);                       // the switch clears to the carried setup cards
    scroll.mockClear();
    return {scroll, show, scrollUp};
  }

  test('the history loading into the cleared chat lands at the end at once', () => {
    const page = opened();
    page.show([...agentB, setupCard]);
    expect(page.scroll).toHaveBeenCalledTimes(1);
    expect(page.scroll).toHaveBeenCalledWith('auto');
  });

  test('setup cards taller than the chat, the view left on them: the open still lands at the end', () => {
    const page = opened();
    page.scrollUp();                         // the view sits on the carried cards
    page.show([...agentB, setupCard]);
    expect(page.scroll).toHaveBeenCalledWith('auto');
  });

  test('an empty chat filled later by the server copy lands at the end', () => {
    const page = opened();
    page.show([setupCard]);                  // no saved rows on this device
    expect(page.scroll).not.toHaveBeenCalled();
    page.show([...agentB, setupCard]);       // the server history arrives
    expect(page.scroll).toHaveBeenCalledWith('auto');
  });

  test('after the open, a new reply follows a reader at the end as before (smooth)', () => {
    const page = opened();
    page.show(agentB);
    page.scroll.mockClear();
    page.show([...agentB, {type: 'assistant', content: 'one more'}]);
    expect(page.scroll).toHaveBeenCalledWith('smooth');
  });

  test('after the open, older rows loading above do not pull a reader who scrolled up', () => {
    const page = opened();
    page.show(agentB);
    page.scrollUp();
    page.scroll.mockClear();
    page.show([{type: 'user', content: 'older'}, {type: 'assistant', content: 'older reply'}, ...agentB]);
    expect(page.scroll).not.toHaveBeenCalled();
  });
});

// rv_278 M3: rows put in front (the server's older history, a page loaded as the reader scrolls
// up) leave the last row the same: no move of the end.  chatEnd counted rows, so a prepend read
// as a new row, and a reader at the top under their own unanswered message was pulled down.
describe('older rows put in front are no move of the end (rv_278 M3)', () => {
  const own = {type: 'user', content: 'still waiting', timestamp: '2026-12-13T06:00:00Z'};
  const reply = {type: 'assistant', content: 'earlier reply', timestamp: '2026-12-13T05:59:00Z'};
  const older = [{type: 'user', content: 'old q', timestamp: '2026-12-01T00:00:00Z'},
    {type: 'assistant', content: 'old a', timestamp: '2026-12-01T00:00:05Z'}];
  const follows = (before, now, wasAtEnd) => helpers.followsNewMessages({
    lastType: now[now.length - 1].type, shouldScroll: false, wasAtEnd,
    endBefore: helpers.chatEnd(before), endNow: helpers.chatEnd(now)});

  test('a reader scrolled up to the top is not moved, even under their own last message', () => {
    expect(follows([reply, own], [...older, reply, own], false)).toBe(false);
  });

  test('a reader at the end stays at the end', () => {
    expect(follows([reply, own], [...older, reply, own], true)).toBe(true);
  });

  test("the person's own new message still follows from anywhere", () => {
    expect(follows([reply], [reply, own], false)).toBe(true);
  });

  test('a new reply still follows a reader at the end, and not one scrolled up', () => {
    const next = {type: 'assistant', content: 'answer', timestamp: '2026-12-13T06:00:09Z'};
    expect(follows([reply, own], [reply, own, next], true)).toBe(true);
    expect(follows([reply, own], [reply, own, next], false)).toBe(false);
  });

  test("the page's own effects: older rows put in front while scrolled up do not scroll", () => {
    const probe = {};
    const scroll = jest.fn();
    const view = render(<Page messages={[reply, own]} tick={0} scrollToBottom={scroll} probe={probe} />);
    act(() => { jest.advanceTimersByTime(60); });
    scroll.mockClear();
    const box = view.getByTestId('box');
    sized(box);
    box.scrollTop = 0; // the reader scrolls up to the top
    act(() => { box.dispatchEvent(new Event('scroll')); });
    view.rerender(<Page messages={[...older, reply, own]} tick={0} scrollToBottom={scroll} probe={probe} />);
    act(() => { jest.advanceTimersByTime(60); });
    expect(scroll).not.toHaveBeenCalled();
  });
});
