/* eslint-disable */
/**
 * #194 (owner 9 Dec: "the typing follows each voice piece and pauses with it").
 *
 * A reply HARTOS says itself (`voiced`) comes as clips, one sentence each, under the reply's
 * request id; each clip carries the words it says.  The page types the reply's line to the end of
 * the words of the clip being said and the line waits there for the reply's next part, however
 * long it takes (TypeWriterSubtitle upTo): HARTOS gives every part one outcome, its clip or a tell,
 * with no clock (live 12-03: sentences took 5.5 s and 12.4 s).  Until its first clip starts it
 * types by its clock as before; its last clip, a clip that cannot play, a part the page says
 * itself, a barge-in and a lost connection let it type on, so the line is never left short.
 *
 * Measured 8 Dec (#194): a story typed through in seconds while its first sentence was said.
 *
 * Demopage is too large to render, so the two functions are cut out and run as written.
 * Red by reading on unchanged code: typeWithVoice / typeWithClip do not exist (the cut fails),
 * playPushedTts never tells the typing a clip started, and ChatMessageList passes no upTo.
 */
import fs from 'fs';
import path from 'path';
import React from 'react';
import {render} from '@testing-library/react';
import {typedThroughWords} from '../../pages/chat/TypeWriterSubtitle';

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');

function cutFollow() {
  const a = SRC.indexOf('  const typeWithVoice = (requestId, text) => {');
  if (a < 0) throw new Error('Demopage: typeWithVoice not found');
  const m = SRC.indexOf('  const typeWithClip = (data, settled = false) => {', a);
  if (m < 0) throw new Error('Demopage: typeWithClip not found after typeWithVoice');
  const b = SRC.indexOf('\n  };', m);
  return SRC.slice(a, b + '\n  };'.length);
}

const REPLY = 'Once upon a time, a fox lived by the river. Every night he counted the stars. '
  + 'Then he slept.';
const S1 = 'Once upon a time, a fox lived by the river.';
const S2 = 'Every night he counted the stars.';
const S3 = 'Then he slept.';
const clip = (i, words, final = false, id = 'req-1') => (
  {request_id: id, text: [words], sentence_index: i, sentence_final: final});

function page() {
  const holds = [];
  const scope = {
    voiceTypingRef: {current: {text: null, requestId: null, from: 0}},
    setTypingHold: (h) => holds.push(h),
    typedThroughWords,
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  const fns = new Function(...names, `${cutFollow()}\nreturn {typeWithVoice, typeWithClip};`)(
    ...names.map((n) => scope[n]));
  return {...fns, holds, last: () => holds[holds.length - 1]};
}

describe('the reply types with its voice, piece by piece (#194)', () => {
  test('each clip lets the line type to the end of its words; the last one to the end', () => {
    const p = page();
    p.typeWithVoice('req-1', REPLY);
    expect(p.last()).toBeNull(); // by its clock until its voice starts
    p.typeWithClip(clip(0, S1));
    expect(p.last()).toEqual({text: REPLY, upTo: S1.length});
    p.typeWithClip(clip(1, S2));
    expect(p.last()).toEqual({text: REPLY, upTo: REPLY.indexOf(S2) + S2.length});
    p.typeWithClip(clip(2, S3, true));
    expect(p.last()).toBeNull();
  });

  test('a slow next part keeps the line waiting: there is no clock', () => {
    jest.useFakeTimers();
    try {
      const p = page();
      p.typeWithVoice('req-1', REPLY);
      p.typeWithClip(clip(0, S1));
      jest.advanceTimersByTime(12400); // live 12-03: a sentence took 12.4 s on a loaded CPU
      expect(p.last()).toEqual({text: REPLY, upTo: S1.length});
      p.typeWithClip(clip(1, S2));
      expect(p.last()).toEqual({text: REPLY, upTo: REPLY.indexOf(S2) + S2.length});
    } finally {
      jest.useRealTimers();
    }
  });

  test('a clip that cannot play, or a part the page says itself, lets the line type on', () => {
    const p = page();
    p.typeWithVoice('req-1', REPLY);
    p.typeWithClip(clip(0, S1));
    p.typeWithClip(clip(1, S2), true);
    expect(p.last()).toBeNull();
    p.typeWithClip(clip(1, S2));
    p.typeWithClip({request_id: 'req-1'}, true); // the page's own saying (typeByClock)
    expect(p.last()).toBeNull();
  });

  test('a barge-in or a lost connection lets the line type on; later clips change nothing', () => {
    const p = page();
    p.typeWithVoice('req-1', REPLY);
    p.typeWithClip(clip(0, S1));
    p.typeWithVoice(null, null);
    expect(p.last()).toBeNull();
    const before = p.holds.length;
    p.typeWithClip(clip(1, S2));
    expect(p.holds.length).toBe(before);
  });

  test('a clip of another turn, or words not in the line, change nothing', () => {
    const p = page();
    p.typeWithVoice('req-1', REPLY);
    p.typeWithClip(clip(0, S1));
    const before = p.holds.length;
    p.typeWithClip(clip(0, S2, false, 'req-other'));
    p.typeWithClip(clip(1, 'Words of an earlier message of the turn.'));
    expect(p.holds.length).toBe(before);
    expect(p.last()).toEqual({text: REPLY, upTo: S1.length});
  });

  test('a new voiced reply starts by its clock and the last reply\'s clips change nothing', () => {
    const p = page();
    p.typeWithVoice('req-1', REPLY);
    p.typeWithClip(clip(0, S1));
    p.typeWithVoice('req-2', 'A new reply.');
    expect(p.last()).toBeNull();
    const before = p.holds.length;
    p.typeWithClip(clip(1, S2));
    expect(p.holds.length).toBe(before);
  });
});

describe('the page wires it (#194)', () => {
  const PLAYER = (() => {
    const a = SRC.indexOf('  const playPushedTts = useCallback((data, {startAt} = {}) => {');
    return SRC.slice(a, SRC.indexOf('\n  }, []);', a));
  })();

  test('a clip starting or failing tells the typing; a clip ending leaves it waiting', () => {
    const onStart = PLAYER.slice(PLAYER.indexOf('onStart: () => {'), PLAYER.indexOf('onEnd:'));
    expect(onStart).toMatch(/typeWithClip\(data\);/);
    const rest = PLAYER.slice(PLAYER.indexOf('onEnd:'));
    expect(rest.slice(0, rest.indexOf('onError:'))).not.toMatch(/typeWithClip/);
    expect(rest.slice(rest.indexOf('onError:'))).toMatch(/typeWithClip\(data, true\)/);
  });

  test('a voiced reply starts its typing with its voice; what the page says types by its clock',
    () => {
      const a = SRC.indexOf('      if (hasText && !hasAudio) {');
      const branch = SRC.slice(a, SRC.indexOf('      if (hasAudio) {', a));
      const voiced = branch.slice(branch.indexOf('if (!parsed.voiced) {'));
      expect(voiced).toMatch(/typeWithVoice\(parsed\.request_id, extractedText\);/);
      expect(voiced).toMatch(
        /const typeByClock = \(\) => typeWithClip\(\{request_id: parsed\.request_id\}, true\);/);
      expect(voiced).toMatch(/sayAll: \(\) => \{ typeByClock\(\); return speakHere\(\); \}/);
      expect(voiced).toMatch(/say: \(words\) => \{ typeByClock\(\); return tts\.speak\(words\); \}/);
    });

  test('a barge-in and a lost connection let the line type on', () => {
    const a = SRC.indexOf('  cutEarlierSpeechRef.current = () => {');
    expect(SRC.slice(a, SRC.indexOf('\n  };', a))).toMatch(/typeWithVoice\(null, null\);/);
    const d = SRC.indexOf("realtimeService.on('disconnected', (state) => {");
    expect(SRC.slice(d, SRC.indexOf('\n    });', d))).toMatch(
      /clipsUnreachable\(getTtsAudioElement\(\)\);\s*typeWithVoice\(null, null\);/);
  });

  test('the chat list gets the hold', () => {
    expect(SRC).toMatch(/<ChatMessageList[\s\S]{0,400}typingHold=\{typingHold\}/);
  });
});

// ChatMessageList's imports, mocked as ChatMessageListAgentUi.test.js mocks them.
jest.mock('lottie-react', () => ({__esModule: true, default: () => null}));
jest.mock('../../assets/hourglass-lottie.json', () => ({}), {virtual: true});
jest.mock('../../pages/chat/ThinkingProcessContainer', () => ({__esModule: true, default: () => null}));
jest.mock('../../pages/chat/WorkflowFlowchart', () => ({__esModule: true, default: () => null}));
jest.mock('../../pages/chat/SetupProgressCard', () => ({__esModule: true, default: () => null}));
jest.mock('lucide-react', () => ({FileText: () => null}));
jest.mock('markdown-to-jsx', () => {
  const React = require('react');
  return {__esModule: true, default: ({children}) => <div>{children}</div>};
});
jest.mock('../../services/realtimeService', () => ({
  __esModule: true,
  default: {on: jest.fn(() => () => {}), off: jest.fn()},
}));
jest.mock('../../config/apiBase', () => ({API_BASE_URL: ''}));
jest.mock('qrcode.react', () => ({QRCodeSVG: () => null}));
jest.mock('../../services/socialApi', () => ({
  agentFormApi: {submit: jest.fn()},
  chatApi: {vaultStore: jest.fn()},
  consentApi: {grant: jest.fn(), decline: jest.fn()},
  notificationsApi: {markRead: jest.fn(() => Promise.resolve({}))},
}));
jest.mock('../../pages/chat/TypeWriterSubtitle', () => {
  const actual = jest.requireActual('../../pages/chat/TypeWriterSubtitle');
  const React = require('react');
  return {
    __esModule: true,
    ...actual,
    default: ({text, upTo}) => (
      <span data-testid="typewriter" data-upto={upTo === undefined ? 'none' : String(upTo)}>{text}</span>),
  };
});

describe('the chat list holds only the line the voice is saying (#194)', () => {
  // eslint-disable-next-line global-require
  const ChatMessageList = require('../../pages/chat/ChatMessageList').default;
  const base = {
    setMessages: () => {}, isRequestInFlight: false, currentThinkingId: null,
    isTextMode: false, videoUrl: null, idleVideoUrl: null, progress: 0,
    messagesEndRef: {current: null}, duration: 3,
  };

  test('the typing line gets its hold', () => {
    const {getByTestId} = render(
      <ChatMessageList {...base} messages={[{type: 'assistant', content: REPLY}]}
        animatingMessageIndex={0} typingHold={{text: REPLY, upTo: 20}} />);
    expect(getByTestId('typewriter').getAttribute('data-upto')).toBe('20');
  });

  test('another line, or no hold, types by its clock', () => {
    const {getByTestId} = render(
      <ChatMessageList {...base} messages={[{type: 'assistant', content: 'Another reply.'}]}
        animatingMessageIndex={0} typingHold={{text: REPLY, upTo: 20}} />);
    expect(getByTestId('typewriter').getAttribute('data-upto')).toBe('none');
  });
});
