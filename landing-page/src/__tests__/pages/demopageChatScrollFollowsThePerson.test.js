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

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');
function cut(src, start, end) {
  const a = src.indexOf(start);
  if (a < 0) throw new Error(`marker not found: ${start}`);
  const b = src.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`end marker not found: ${end}`);
  return src.slice(a, b);
}
// eslint-disable-next-line no-new-func
const helpers = new Function('window', `${cut(SRC, 'export function chatScrollBox(endEl) {',
  '\n// Samples per captured mic frame').replace(/export /g, '')}
  return {chatScrollBox, boxAtEnd, followsNewMessages};`)(window);
const effects = cut(SRC, '  const chatAtEndRef = useRef(true);', '  const scrollToBottom = () => {');
// eslint-disable-next-line no-new-func
const runEffects = new Function('useRef', 'useEffect', 'chatScrollBox', 'boxAtEnd', 'followsNewMessages',
  'messagesEndRef', 'messages', 'shouldScroll', 'setShouldScroll', 'scrollToBottom', 'probe',
  `${effects}\nprobe.chatAtEndRef = chatAtEndRef;`);

function Page({messages, tick, scrollToBottom, probe}) {
  const messagesEndRef = useRef(null);
  const [shouldScroll, setShouldScroll] = useState(false);
  runEffects(useRef, useEffect, helpers.chatScrollBox, helpers.boxAtEnd, helpers.followsNewMessages,
    messagesEndRef, messages, shouldScroll, setShouldScroll, scrollToBottom, probe);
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
