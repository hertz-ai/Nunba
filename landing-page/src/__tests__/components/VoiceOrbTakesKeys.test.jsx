/**
 * The floating window asks for the person's keys while they type in it, and
 * gives them back when they are done (owner 2026-11-29: "not able to inline
 * type answers within the floating window of nunba desktop ... despite cursor
 * blinks").
 *
 * The window is set never to take keys when it appears (WS_EX_NOACTIVATE,
 * desktop/platform_utils.set_window_floating_presence), so a click gave its
 * fields a caret while every key went to the app the person came from.  The
 * page now tells the window (pywebview js_api on_companion_keys) when a text
 * field takes focus and when typing ends; the Win32 side is pinned by Nunba
 * tests/test_companion_takes_keys.py.
 */
import { render, act, screen } from '@testing-library/react';
import React from 'react';

const handlers = {};
jest.mock('../../services/realtimeService', () => ({
  __esModule: true,
  default: {
    on: (ev, fn) => { handlers[ev] = fn; return () => { delete handlers[ev]; }; },
    off: (ev) => { delete handlers[ev]; },
  },
}));
jest.mock('../../hooks/useComputerActivity', () => ({
  __esModule: true,
  default: () => ({activity: null, liveRun: null}),
}));
jest.mock('../../components/VoiceVisualizer', () => ({
  __esModule: true,
  default: () => <div data-testid="viz" />,
}));
jest.mock('../../config/apiBase', () => ({API_BASE_URL: ''}));
jest.mock('../../constants/events', () => ({NUNBA_CAMERA_CONSENT: 'evt'}));
jest.mock('qrcode.react', () => ({QRCodeSVG: () => null}));
jest.mock('../../services/socialApi', () => ({
  consentApi: {grant: jest.fn(() => Promise.resolve({})), decline: jest.fn(() => Promise.resolve({}))},
  notificationsApi: {markRead: jest.fn(() => Promise.resolve({}))},
  dashboardApi: {},
}));

beforeAll(() => {
  global.Audio = class {
    set preload(v) {}
    set src(v) {}
    set onloadedmetadata(v) {}
    set onerror(v) {}
  };
});

let keys;
beforeEach(() => {
  keys = jest.fn();
  window.pywebview = {api: {on_companion_keys: keys, on_companion_presence: jest.fn()}};
});
afterEach(() => {
  delete window.pywebview;
  document.body.innerHTML = '';
});

// eslint-disable-next-line import/first, import/order
import VoiceOrbPage, { takesTyping } from '../../components/VoiceOrb/VoiceOrbPage';

function field(type = 'text') {
  const el = document.createElement(type === 'textarea' ? 'textarea' : 'input');
  if (type !== 'textarea') el.type = type;
  document.body.appendChild(el);
  return el;
}

function focusIn(el, from = null) {
  act(() => { el.dispatchEvent(new FocusEvent('focusin', {bubbles: true, relatedTarget: from})); });
}

function focusOut(el, to = null) {
  act(() => { el.dispatchEvent(new FocusEvent('focusout', {bubbles: true, relatedTarget: to})); });
}

test('clicking into the typed-answer field asks the window for the keys', () => {
  render(<VoiceOrbPage />);
  focusIn(field());
  expect(keys.mock.calls).toEqual([[true]]);
});

test('leaving the field for something that is not a field gives the keys back', () => {
  render(<VoiceOrbPage />);
  const a = field();
  focusIn(a);
  focusOut(a, null);
  expect(keys.mock.calls).toEqual([[true], [false]]);
});

test('tabbing from one field to the next sends nothing', () => {
  render(<VoiceOrbPage />);
  const a = field();
  const b = field('password');      // the typed credential
  focusIn(a);
  focusOut(a, b);
  focusIn(b, a);
  expect(keys.mock.calls).toEqual([[true]]);
});

test('a button or a checkbox never asks for the keys', () => {
  render(<VoiceOrbPage />);
  focusIn(field('checkbox'));
  const button = document.createElement('button');
  document.body.appendChild(button);
  focusIn(button);
  expect(keys).not.toHaveBeenCalled();
});

test('the window losing focus gives the keys back', () => {
  render(<VoiceOrbPage />);
  focusIn(field('textarea'));
  act(() => { window.dispatchEvent(new Event('blur')); });
  expect(keys.mock.calls).toEqual([[true], [false]]);
});

test('after giving the keys back, the next field asks again', () => {
  render(<VoiceOrbPage />);
  const a = field();
  focusIn(a);
  focusOut(a, null);
  focusIn(a);
  expect(keys.mock.calls).toEqual([[true], [false], [true]]);
});

test('closing the page gives the keys back', () => {
  const view = render(<VoiceOrbPage />);
  focusIn(field());
  view.unmount();
  expect(keys.mock.calls).toEqual([[true], [false]]);
});

test('outside the floating window nothing is sent', () => {
  delete window.pywebview;
  render(<VoiceOrbPage />);
  focusIn(field());
  expect(keys).not.toHaveBeenCalled();
});

// An agent's question with a typed field, as HARTOS person_ask sends it.
const QUESTION = {
  type: 'form',
  msg_id: 'ask-home-name',
  ask_id: 'ask-home-name',
  agent_id: '95568353503',
  title: 'Agent Speech Buddy asks you',
  fields: [{name: 'home_name', type: 'text', label: 'What does the family call the child at home?'}],
  agent_name: 'Speech Buddy',
};

async function afterTheCardCloses() {
  await act(async () => { await new Promise((r) => setTimeout(r, 5)); });
}

test("answering the card whose field held the keys gives them back (rv_keys F3)", async () => {
  render(<VoiceOrbPage />);
  act(() => { handlers['agent.ui.update'](QUESTION); });
  const answer = screen.getByLabelText('What does the family call the child at home?');
  // The person clicks into the field and types: the window stays up for
  // IDLE_MS after that, so only the card closing can give the keys back
  // here (a hide would also give them back, and would prove nothing).
  act(() => { window.dispatchEvent(new MouseEvent('mousedown')); answer.focus(); });
  act(() => { answer.dispatchEvent(new KeyboardEvent('keydown', {key: 'Z', bubbles: true})); });
  expect(keys.mock.calls).toEqual([[true]]);
  // Answered on another surface: the card and its field leave, and a removed
  // field sends no focusout.
  act(() => { handlers['ask.answered']({ask_id: QUESTION.ask_id}); });
  await afterTheCardCloses();
  expect(screen.queryByLabelText('What does the family call the child at home?')).toBeNull();
  expect(screen.getByTestId('voice-orb').getAttribute('data-presence')).toBe('shown');
  expect(keys.mock.calls).toEqual([[true], [false]]);
});

test('a card closing while the person types in another field keeps the keys', async () => {
  render(<VoiceOrbPage />);
  act(() => { handlers['agent.ui.update'](QUESTION); });
  const bar = field();               // the input bar, outside the card
  act(() => { window.dispatchEvent(new MouseEvent('mousedown')); bar.focus(); });
  expect(keys.mock.calls).toEqual([[true]]);
  act(() => { handlers['ask.answered']({ask_id: QUESTION.ask_id}); });
  await afterTheCardCloses();
  expect(screen.getByTestId('voice-orb').getAttribute('data-presence')).toBe('shown');
  expect(keys.mock.calls).toEqual([[true]]);
  expect(document.activeElement).toBe(bar);
});

describe('an agent starts speaking while a field holds the keys', () => {
  beforeEach(() => { jest.useFakeTimers(); });
  afterEach(() => { jest.useRealTimers(); });

  function typingThenAgentSpeaks() {
    render(<VoiceOrbPage />);
    act(() => { window.dispatchEvent(new MouseEvent('mousedown')); });   // card up
    const a = field();
    act(() => { a.focus(); });
    expect(keys.mock.calls).toEqual([[true]]);
    act(() => { handlers.tts({audio_url: '/a.wav'}); });                 // agent speaks
    return a;
  }

  test('the card going to the orb gives the keys back and the field its caret', () => {
    const a = typingThenAgentSpeaks();
    // No key, no pointer, no open card for longer than the idle window: the
    // window is cut to the orb and the field is out of view.
    act(() => { jest.advanceTimersByTime(8000); });
    expect(keys.mock.calls).toEqual([[true], [false]]);
    expect(document.activeElement).not.toBe(a);
  });

  test('typing keeps the card, so the keys stay with the field', () => {
    const a = typingThenAgentSpeaks();
    for (let i = 0; i < 8; i += 1) {
      act(() => {
        a.dispatchEvent(new KeyboardEvent('keydown', {key: 'a', bubbles: true}));
        jest.advanceTimersByTime(1000);
      });
    }
    expect(keys.mock.calls).toEqual([[true]]);
    expect(document.activeElement).toBe(a);
  });
});

test('takesTyping: text fields and editable elements only', () => {
  expect(takesTyping(field())).toBe(true);
  expect(takesTyping(field('password'))).toBe(true);
  expect(takesTyping(field('textarea'))).toBe(true);
  expect(takesTyping({tagName: 'DIV', isContentEditable: true})).toBe(true);
  expect(takesTyping(field('checkbox'))).toBe(false);
  expect(takesTyping(field('submit'))).toBe(false);
  expect(takesTyping(document.createElement('div'))).toBe(false);
  expect(takesTyping(null)).toBe(false);
});
