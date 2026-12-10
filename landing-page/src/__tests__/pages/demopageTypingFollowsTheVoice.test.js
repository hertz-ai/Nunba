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
import {act, render} from '@testing-library/react';
import {typedThroughWords} from '../../pages/chat/TypeWriterSubtitle';
import {replyFace, addSentence, sentencesFrom} from '../../utils/liveAvatar';

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');

function cutFollow() {
  const a = SRC.indexOf('  const typeWithVoice = (requestId, text, byClock = false) => {');
  if (a < 0) throw new Error('Demopage: typeWithVoice not found');
  const m = SRC.indexOf('  const typeWithClip = (data, how = false, next = null) => {', a);
  if (m < 0) throw new Error('Demopage: typeWithClip not found after typeWithVoice');
  const b = SRC.indexOf('\n  };', m);
  return SRC.slice(a, b + '\n  };'.length);
}

// typeWithFace as written (#194 review: a face reply types with its face pieces).
function cutFace() {
  const a = SRC.indexOf('  const typeWithFace = (t) => {');
  if (a < 0) throw new Error('Demopage: typeWithFace not found');
  const b = SRC.indexOf('\n  };', a);
  return SRC.slice(a, b + '\n  };'.length);
}

const REPLY = 'Once upon a time, a fox lived by the river. Every night he counted the stars. '
  + 'Then he slept.';
const S1 = 'Once upon a time, a fox lived by the river.';
const S2 = 'Every night he counted the stars.';
const S3 = 'Then he slept.';
const clip = (i, words, final = false, id = 'req-1') => (
  {request_id: id, text: [words], sentence_index: i, sentence_final: final});

const TURN = 'msg_1796818304470_pt6v54';
const IDLE = '/idle/365.mp4';
const FACE = 'blob:/live/face-1';

// The page's typing as written: typeWithVoice, typeWithClip and typeWithFace, with the reply's
// face (when one plays) in liveAvatarRef and its pieces in live.rec (startFace).
function page() {
  const holds = [];
  const rows = []; // every setAnimatingMessageIndex
  const live = {requestId: TURN, rec: replyFace(new Map(), FACE)};
  const liveAvatarRef = {current: live};
  const scope = {
    voiceTypingRef: {current: {text: null, requestId: null, from: 0}},
    setTypingHold: (h) => holds.push(h),
    setAnimatingMessageIndex: (v) => rows.push(v),
    typedThroughWords,
    liveAvatarRef,
    sentencesFrom,
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  const fns = new Function(...names,
    `${cutFollow()}\n${cutFace()}\nreturn {typeWithVoice, typeWithClip, typeWithFace};`)(
    ...names.map((n) => scope[n]));
  return {
    ...fns, holds, rows, live, liveAvatarRef, last: () => holds[holds.length - 1],
    // One piece of the reply's face as HARTOS sends it: the clip payload plus the stream and the
    // reply's length so far (video_seconds), each piece under the turn's own id.
    piece: (i, words, seconds, final = false) => addSentence(live.rec, {
      request_id: TURN, text: [words], sentence_index: i, sentence_final: final,
      generated_video_url: FACE, video_seconds: seconds}),
  };
}

describe('the reply types with its voice, piece by piece (#194)', () => {
  test('each clip lets the line type to the end of its words; the last one to the end', () => {
    const p = page();
    p.typeWithVoice('req-1', REPLY);
    // Named and held at its start until its voice is heard (walk W40, 10 Dec: it typed by its
    // clock 3-13 s before the voice), never drawn whole (#194 review).
    expect(p.last()).toEqual({text: REPLY, upTo: 0});
    p.typeWithClip(clip(0, S1));
    expect(p.last()).toEqual({text: REPLY, upTo: S1.length});
    p.typeWithClip(clip(1, S2));
    expect(p.last()).toEqual({text: REPLY, upTo: REPLY.indexOf(S2) + S2.length});
    // The last one: the rest types by its clock, still named, so it types over the idle clip too.
    p.typeWithClip(clip(2, S3, true));
    expect(p.last()).toEqual({text: REPLY, upTo: null});
  });

  // rv_M1210 F1: HARTOS tells nothing when the turn's reply goes unsaid, so a line none of whose
  // pieces was heard types on by its clock after 25 s; one whose voice came is never moved by it.
  test('a line whose voice never comes types on by its clock after 25 s (fallback only)', () => {
    jest.useFakeTimers();
    try {
      const p = page();
      p.typeWithVoice('req-1', REPLY);
      jest.advanceTimersByTime(24900);
      expect(p.last()).toEqual({text: REPLY, upTo: 0});
      jest.advanceTimersByTime(200);
      expect(p.last()).toEqual({text: REPLY, upTo: null});
      const q = page();
      q.typeWithVoice('req-1', REPLY);
      q.typeWithClip(clip(0, S1));
      jest.advanceTimersByTime(60000);
      expect(q.last()).toEqual({text: REPLY, upTo: S1.length});
      q.typeWithVoice('req-2', 'A new reply.'); // the old reply's timer never touches the new line
      jest.advanceTimersByTime(24000);
      expect(q.last()).toEqual({text: 'A new reply.', upTo: 0});
    } finally {
      jest.useRealTimers();
    }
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
    expect(p.last()).toEqual({text: REPLY, upTo: null});
    p.typeWithClip(clip(1, S2));
    p.typeWithClip({request_id: 'req-1'}, true); // the page's own saying (typeByClock)
    expect(p.last()).toEqual({text: REPLY, upTo: null});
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

  test('a new voiced reply waits for its own voice; the last reply\'s clips change nothing', () => {
    const p = page();
    p.typeWithVoice('req-1', REPLY);
    p.typeWithClip(clip(0, S1));
    p.typeWithVoice('req-2', 'A new reply.');
    expect(p.last()).toEqual({text: 'A new reply.', upTo: 0});
    const before = p.holds.length;
    p.typeWithClip(clip(1, S2));
    expect(p.holds.length).toBe(before);
  });

  // #194 review, defect 2: an audio-mode answer stayed raw text after its voice, until the next
  // reply ('# Quick Lesson: Rainbows' never became a heading).
  test("the end of the reply's last clip shows it whole (formatted); an earlier clip's end, or "
    + "another turn's, leaves the line typing", () => {
    const p = page();
    p.typeWithVoice('req-1', REPLY);
    p.typeWithClip(clip(0, S1), 'ended');
    p.typeWithClip(clip(2, S3, true, 'req-other'), 'ended');
    expect(p.rows).toEqual([]);
    p.typeWithClip(clip(2, S3, true), 'ended');
    expect(p.rows).toEqual([null]);
  });
});

describe('a face reply types with its face pieces (#194 review, defect 1)', () => {
  test("the face's first frames type its first piece; each later piece types as the face reaches "
    + 'it; the last one lets the line go', () => {
    const p = page();
    p.piece(0, S1, 3);
    p.piece(1, S2, 7);
    p.piece(2, S3, 12, true);
    p.typeWithVoice(TURN, REPLY);
    p.typeWithFace(0.04); // the face layer's first timeupdate
    expect(p.last()).toEqual({text: REPLY, upTo: S1.length});
    const before = p.holds.length;
    p.typeWithFace(1.5); // the same piece: nothing new
    expect(p.holds.length).toBe(before);
    p.typeWithFace(3.25);
    expect(p.last()).toEqual({text: REPLY, upTo: REPLY.indexOf(S2) + S2.length});
    p.typeWithFace(7.5);
    expect(p.last()).toEqual({text: REPLY, upTo: null});
  });

  test('a piece still to come keeps the line at the end of the last piece the face has', () => {
    const p = page();
    p.piece(0, S1, 3);
    p.typeWithVoice(TURN, REPLY);
    p.typeWithFace(0.04);
    p.typeWithFace(3.4); // past every piece it has: the line waits there
    expect(p.last()).toEqual({text: REPLY, upTo: S1.length});
    p.piece(1, S2, 7); // the next piece comes while the face plays
    p.typeWithFace(3.6);
    expect(p.last()).toEqual({text: REPLY, upTo: REPLY.indexOf(S2) + S2.length});
  });

  test("another turn's face, or no face, moves nothing", () => {
    const p = page();
    p.piece(0, S1, 3);
    p.typeWithVoice('another-turn', 'Another reply.');
    const before = p.holds.length;
    p.typeWithFace(0.04);
    expect(p.holds.length).toBe(before);
    p.typeWithVoice(TURN, REPLY);
    p.liveAvatarRef.current = null;
    p.typeWithFace(0.04);
    expect(p.last()).toEqual({text: REPLY, upTo: 0});
  });
});

// #40 for the speech therapy demo; #194 on the #39 walk (Quick Lesson 365, Video Mode, 10 Dec).
// Red by reading on unchanged code: a piece's words are looked for as written, so a reply with
// marks never found its piece and ran on by its clock (wb171o: 3.5 s ahead of the face's first
// frame, and stayed ahead) or waited a whole piece (g33jmb, 28 s); a piece cut at 200 characters
// waited there while its voice said the rest; typeWithFace never looks at the next piece; and the
// last piece let go of the line unnamed, so over the idle clip its rest showed whole at once.
describe('the line never types ahead of the face piece being said (#194, #39 walk)', () => {
  // As Quick Lesson wrote it (nunba_db), and its pieces as HARTOS said them: marks cut.
  const LESSON = "Here's your quick lesson!\n\n**Why is the sky blue?**\n\nThe sky appears blue "
    + 'because of Rayleigh scattering.\n\n**Three easy points:**\n- Sunlight contains all colors '
    + 'of the rainbow\n- Blue light scatters more easily';
  const P0 = "Here's your quick lesson! Why is the sky blue?";
  const P1 = 'The sky appears blue because of Rayleigh scattering.';
  const P2 = 'Three easy points: Sunlight contains all colors of the rainbow Blue light scatters '
    + 'more easily';

  // rv_194b F2 + walk W40 (10 Dec): no clock of the page's own holds the line or lets it go, and
  // the line waits at its start until the face plays its first piece: the piece's arrival
  // (1.6 s after the answer on wb171o) moves nothing, the face's first frame does.
  test('from the answer it waits at its start; the face playing its first piece types it; no page '
    + 'clock moves it', () => {
    jest.useFakeTimers();
    try {
      const p = page();
      p.typeWithVoice(TURN, LESSON);
      expect(p.last()).toEqual({text: LESSON, upTo: 0});
      jest.advanceTimersByTime(20000);
      p.piece(0, P0, 3); // playReply: the face's first piece came; nothing types yet
      jest.advanceTimersByTime(4000);
      expect(p.holds).toHaveLength(1);
      const end0 = LESSON.indexOf('blue?') + 5; // its words' end ("**" is closed for drawing)
      p.typeWithFace(0.04); // the face's first frame
      expect(p.last()).toEqual({text: LESSON, upTo: end0});
      p.piece(1, P1, 7);
      p.typeWithFace(1.0); // its next piece has come: the first one's end, its own marks and all
      expect(LESSON.slice(0, p.last().upTo))
        .toBe("Here's your quick lesson!\n\n**Why is the sky blue?**");
      p.typeWithFace(3.2);
      expect(LESSON.slice(0, p.last().upTo)).toMatch(/scattering\.$/);
    } finally {
      jest.useRealTimers();
    }
  });

  test('a reply written with marks types piece by piece with its face', () => {
    const p = page();
    p.typeWithVoice(TURN, LESSON);
    p.piece(0, P0, 3);
    p.piece(1, P1, 7);
    p.piece(2, P2, 12, true);
    p.typeWithFace(0.04);
    expect(LESSON.slice(0, p.last().upTo)).toBe("Here's your quick lesson!\n\n**Why is the sky blue?**");
    p.typeWithFace(3.2);
    expect(LESSON.slice(0, p.last().upTo))
      .toBe(LESSON.slice(0, LESSON.indexOf('scattering.') + 'scattering.'.length));
    p.typeWithFace(7.1);
    expect(p.last()).toEqual({text: LESSON, upTo: null});
  });

  test("a piece cut at 200 characters types on to the next piece's start once that piece comes",
    () => {
      const LONG = `**Part one:**\n${'word '.repeat(80)}end.\n\n- **Next part** begins here.`;
      const cut = `Part one: ${'word '.repeat(80)}`.slice(0, 200);
      const p = page();
      p.typeWithVoice(TURN, LONG);
      p.piece(0, cut, 26);
      p.typeWithFace(0.04);
      const bare = p.last().upTo;
      expect(bare).toBeLessThan(LONG.indexOf('end.'));
      p.typeWithFace(1.5); // the same piece, nothing new: no new hold
      expect(p.last().upTo).toBe(bare);
      p.piece(1, 'Next part begins here.', 28, true);
      p.typeWithFace(1.8);
      expect(p.last()).toEqual({text: LONG, upTo: LONG.indexOf('end.') + 4});
    });

  test('a first piece heard whose words are not in the line lets it type on by its clock from then',
    () => {
      const p = page();
      p.typeWithVoice(TURN, LESSON);
      p.piece(0, 'Words of another message of the turn.', 3);
      p.typeWithFace(0.04);
      expect(p.holds).toEqual([{text: LESSON, upTo: 0}, {text: LESSON, upTo: null}]);
    });
});

// Build #38, 9 Dec 17:41 (walk38): Quick Lesson 365's 719-char reply came back as the /chat answer
// ([SYNTHESIS] "action already wrote the answer"), not as a voiced send, and HARTOS said it under
// the turn's own id (TTS _bg).  The answer was drawn whole at t=26.2, 6 s before its voice.  The
// /chat answer branch is cut out and run as written.  Red by reading on unchanged code: it never
// names a row to type and never tells the typing a voice is coming.
const {repeatsShownMessage} = require('../../constants/chatBubble');
const ANSWER = (() => {
  const a = SRC.indexOf('if (!cardConsumedText && !replyPushed && responseText) {');
  const b = SRC.indexOf('} else if (!cardConsumedText && !replyPushed && !resultData.kept) {', a);
  return `${SRC.slice(a, b)}}`;
})();

// The /chat answer branch as written; `typeWithVoice` (the page's own, from page()) when given;
// `speaker`: the page's speaker toggle (ttsEnabledRef).
function answer(mediaMode, initial = [], typeWithVoice = null, speaker = true, saysItself = false) {
  const p = {messages: initial.slice(), typing: null, duration: 0, voices: []};
  const scope = {
    cardConsumedText: false, replyPushed: false, responseText: REPLY,
    resultData: {text: REPLY, source: 'langchain_local', served_by: 'local'},
    turnAgent: {prompt_id: 365}, msgId: TURN, mediaMode,
    repeatsShownMessage,
    setMessages: (v) => { p.messages = typeof v === 'function' ? v(p.messages) : v; },
    setAnimatingMessageIndex: (v) => { p.typing = v; },
    setDuration: (v) => { p.duration = v; },
    typeWithVoice: (id, text, byClock) => {
      p.voices.push([id, text]);
      p.byClock = byClock;
      if (typeWithVoice) typeWithVoice(id, text, byClock);
    },
    setShouldScroll: () => {},
    shouldSpeakLocalReply: () => saysItself, isDraftReply: () => false,
    hasServerAudioPayload: () => false, ttsEnabled: speaker, ttsEnabledRef: {current: speaker},
    tts: {isAvailable: true, speak: () => Promise.resolve()},
    realtimeService: {connected: true}, logger: {log: () => {}, warn: () => {}},
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  new Function(...names, ANSWER)(...names.map((n) => scope[n]));
  return p;
}

describe('a /chat answer HARTOS says types with its voice, as a voiced send does (#194)', () => {
  test.each(['video', 'audio'])('%s mode: the answer row types, and its clips pace it', (mode) => {
    const p = answer(mode, [{type: 'user', content: 'Teach me about rainbows.', messageId: TURN}]);
    expect(p.messages.map((m) => m.type)).toEqual(['user', 'assistant']);
    expect(p.typing).toBe(1);
    expect(p.duration).toBeGreaterThan(0);
    expect(p.voices).toEqual([[TURN, REPLY]]);
    expect(p.byClock).toBe(false); // its clips pace it: it waits for the first
  });

  // #194 (walk W40): the line waits for its first clip, so an answer the page says itself (no
  // live connection: #206 speak-guard) types by its clock, never waits for a clip that never comes.
  test('an answer the page says itself types by its clock', () => {
    const p = answer('audio', [], null, true, true);
    expect(p.voices).toEqual([[TURN, REPLY]]);
    expect(p.byClock).toBe(true);
  });

  test('text mode: HARTOS says nothing, so the answer shows whole, as before', () => {
    const p = answer('text');
    expect(p.messages.map((m) => m.type)).toEqual(['assistant']);
    expect(p.typing).toBeNull();
    expect(p.voices).toEqual([]);
  });

  // rv_194c N1: speaker off, its clips are not played (shouldPlayPushedClip): a story typed by the
  // clock for a minute with no voice.  HEAD drew it whole.
  test.each(['video', 'audio'])('%s mode, speaker off: no voice, so the answer shows whole', (mode) => {
    const p = answer(mode, [], null, false);
    expect(p.messages.map((m) => m.type)).toEqual(['assistant']);
    expect(p.typing).toBeNull();
    expect(p.voices).toEqual([]);
  });

  test("an answer already on screen (its turn's send came first) moves nothing", () => {
    const shown = {type: 'assistant', content: REPLY, requestId: `${TURN}-intermediate-1`};
    const p = answer('video', [shown]);
    expect(p.messages).toEqual([shown]);
    expect(p.typing).toBeNull();
    expect(p.voices).toEqual([]);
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
  const Real = actual.default;
  return {
    __esModule: true,
    ...actual,
    // The real typewriter, marked with the hold it was given: its text is what the row draws.
    default: (props) => (
      <span data-testid="typewriter" data-upto={props.upTo === undefined ? 'none' : String(props.upTo)}>
        <Real {...props} />
      </span>),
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

// What the row DRAWS (#194 review, defect 1), the live failing input: Quick Lesson 365, video mode,
// build #38 9 Dec 17:41 (walk38).  The /chat answer landed while the idle clip was on the panel and
// was drawn whole (TypeWriterSubtitle's idle branch), seconds before its face.  The /chat answer
// branch and the page's typing run as written; ChatMessageList and the real typewriter draw.
// Red by reading on unchanged code: the idle branch draws the whole answer at once.
describe('what the chat draws while the answer is said (#194 review)', () => {
  // eslint-disable-next-line global-require
  const ChatMessageList = require('../../pages/chat/ChatMessageList').default;
  const base = {
    setMessages: () => {}, isRequestInFlight: false, currentThinkingId: null,
    isTextMode: false, idleVideoUrl: IDLE, progress: 0, messagesEndRef: {current: null},
  };
  const drawn = (r) => r.getByTestId('typewriter').textContent;
  beforeEach(() => {
    jest.useFakeTimers();
    jest.setSystemTime(new Date('2026-12-09T12:11:26Z'));
  });
  afterEach(() => { jest.useRealTimers(); });

  test('a video-mode answer is never drawn whole over the idle clip; it types with its face pieces',
    () => {
      const p = page();
      const turn = answer('video', [{type: 'user', content: 'Teach me about rainbows.',
        messageId: TURN}], p.typeWithVoice);
      // The panel: the idle clip (liveFace null), then the reply's face on its layer.
      const list = (videoUrl) => (
        <ChatMessageList {...base} messages={turn.messages} animatingMessageIndex={turn.typing}
          duration={turn.duration} typingHold={p.last()} videoUrl={videoUrl} />);
      const r = render(list(IDLE));
      // From the answer it waits for its voice (walk W40: it typed 3-13 s ahead of it), never
      // drawn whole.
      act(() => { jest.advanceTimersByTime(1000); });
      expect(drawn(r)).toBe('');
      // The face's first piece comes (wb171o: 1.6 s after the answer, its first frame at 3.5 s):
      // nothing types until the face plays it.
      act(() => { jest.advanceTimersByTime(600); });
      p.piece(0, S1, 3);
      r.rerender(list(IDLE));
      act(() => { jest.advanceTimersByTime(1900); });
      expect(drawn(r)).toBe('');
      // The face plays on its own layer; the panel's clip under it stays the idle one (#129).
      p.piece(1, S2, 7);
      p.piece(2, S3, 12, true);
      p.typeWithFace(0.04);
      r.rerender(list(IDLE));
      act(() => { jest.advanceTimersByTime(60000); });
      expect(drawn(r)).toBe(S1);
      p.typeWithFace(3.25);
      r.rerender(list(IDLE));
      act(() => { jest.advanceTimersByTime(60000); });
      expect(drawn(r)).toBe(`${S1} ${S2}`);
      // Its last piece: the rest types by its clock, never drawn whole at once (wb171o's last
      // piece was 644 characters said over 40 s).
      p.typeWithFace(7.5);
      r.rerender(list(IDLE));
      expect(drawn(r)).toBe(`${S1} ${S2}`);
      act(() => { jest.advanceTimersByTime(60000); });
      expect(drawn(r)).toBe(REPLY);
    });

  // #39 walk (wb171o): raw ** showed while the line typed.  Red by reading on unchanged code: the
  // typewriter draws its typed text plain; the reply's markdown is drawn only once it completes.
  test("what has typed is drawn through the reply's own markdown, its open bold closed", () => {
    const md = '**Why is the sky blue?** Because of scattering.';
    const r = render(
      <ChatMessageList {...base} messages={[{type: 'assistant', content: md}]}
        animatingMessageIndex={0} duration={3} typingHold={{text: md, upTo: 6}} videoUrl={FACE} />);
    act(() => { jest.advanceTimersByTime(5000); });
    // markdown-to-jsx is mocked to draw its source: what it was given is the typed part, closed.
    expect(drawn(r)).toBe('**Why**');
  });

  test('a line no voice is saying still shows whole over the idle clip, as before', () => {
    const r = render(
      <ChatMessageList {...base} messages={[{type: 'assistant', content: 'Another reply.'}]}
        animatingMessageIndex={0} duration={3} typingHold={{text: REPLY, upTo: null}}
        videoUrl={IDLE} />);
    expect(drawn(r)).toBe('Another reply.');
  });

  // rv_194c N5: the whole line went through closeTypedMarks too, which cut its closing "_" (raw
  // "_See you soon!" until the row stopped typing).  Drawn whole, the line is as written.
  test('a line shown whole keeps its marks as written: over the idle clip, and once typed through',
    () => {
      const md = 'Bye! _See you soon!_';
      const row = (hold, videoUrl) => (
        <ChatMessageList {...base} messages={[{type: 'assistant', content: md}]}
          animatingMessageIndex={0} duration={2} typingHold={hold} videoUrl={videoUrl} />);
      const idle = render(row(null, IDLE));
      expect(drawn(idle)).toBe(md);
      idle.unmount();
      const r = render(row({text: md, upTo: null}, FACE));
      act(() => { jest.advanceTimersByTime(1000); });
      expect(drawn(r)).not.toBe(md); // still typing: its open "_" is shown cut, not closed
      act(() => { jest.advanceTimersByTime(5000); });
      expect(drawn(r)).toBe(md);
    });
});
