/**
 * A voiced message waits for its own voice, on no clock (hevolve-66e6, 12-03).
 *
 * Live 12-03 on build aefb0bfc0/421aff1a9: HARTOS marks an agent's send `voiced`
 * before any synthesis.  The page waited a fixed 5 s, then said the text itself
 * (claimForPage) and dropped every clip and face that came later.  On a loaded CPU
 * sentence 0 took 5515 ms and sentence 1 12375 ms, so both faces were dropped
 * ("[TTS] Face after the page said it, not played", gui_app.log 08:10:54 and
 * 08:11:07); a Tamil sentence took 25859 ms.  A slow clip looked like a failed one.
 *
 * Now HARTOS gives each part of a voiced message one outcome: its clip, or a
 * small message saying that part will not be said (`voice_failed`, under the
 * message's request id; per sentence it carries the clip's sentence index, its
 * final mark and the sentence's words).  The page waits for that:
 *   - no clip for 5 s, or 12 s: the page says nothing, and the clip still plays;
 *   - the whole message told: the page says it, once, in its place in the turn;
 *   - one sentence told: the page says that sentence in its place, and the
 *     sentences after it play their own clips (hartos-84's review);
 *   - the push connection that carries clips is gone: the page says what it is
 *     still waiting on, once;
 *   - a barge-in's cut holds for a told sentence as for a clip.
 *
 * Demopage's provider tree is not mountable here, so its text-only branch is cut
 * out of Demopage.js and run as written (as demopageTextOnlyVoiceOnTheDeviceUsed
 * does), with the real clip player, guards and turn record; the realtime service
 * is the real one over a fake EventSource.
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');
const BRANCH = (() => {
  const a = SRC.indexOf('      if (hasText && !hasAudio) {');
  if (a < 0) throw new Error('the text-only branch was not found in Demopage.js');
  const b = SRC.indexOf('      if (hasAudio) {', a);
  if (b < 0) throw new Error('the end of the text-only branch was not found');
  return SRC.slice(a, b);
})();

const guards = require('../../utils/ttsGuards');
const {rememberOwnTurn} = require('../../utils/chatRetry');
const {repeatsShownMessage} = require('../../constants/chatBubble');
const clipPlayer = require('../../services/ttsClipPlayer');

function audioElement() {
  return {
    src: '', paused: true, ended: false, onended: null, onerror: null, played: [],
    play() { this.paused = false; this.ended = false; this.played.push(this.src); return Promise.resolve(); },
    finish() { this.paused = true; this.ended = true; if (this.onended) this.onended(); },
  };
}

// The page's own speech: a promise the test settles, so the turn is held while it speaks.
function speaker() {
  const spoken = [];
  const pending = [];
  return {
    spoken,
    speak: (text) => {
      spoken.push(text);
      return new Promise((resolve) => pending.push(resolve));
    },
    finish: () => { pending.splice(0).forEach((resolve) => resolve()); },
  };
}

function page({currentTurn, element, setDuration = () => {}}) {
  const voice = speaker();
  const scope = {
    claimForPage: clipPlayer.claimForPage,
    queueForTurn: clipPlayer.queueForTurn,
    awaitVoice: clipPlayer.awaitVoice,
    getTtsAudioElement: () => element,
    speaksPushedText: guards.speaksPushedText,
    repeatsShownMessage,
    ttsEnabled: true,
    tts: {isAvailable: true, speak: voice.speak},
    requestIdRef: {current: currentTurn},
    cutEarlierSpeechRef: {current: () => {}}, takeHeardTurnRef: {current: () => {}},
    agentInFront: () => ({promptId: undefined, visible: true}),
    setMessages: () => {},
    setAnimatingMessageIndex: () => {},
    setShouldScroll: () => {},
    setDuration,
    setWaitingText: () => {},
    setLoading: () => {},
    setIsRequestInFlight: () => {},
    // Real (fake) time: the test moves the clock.
    setTimeout: (fn, ms) => setTimeout(fn, ms),
    clearTimeout: (t) => clearTimeout(t),
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  const run = new Function(...names, 'parsed', 'extractedText', 'hasText', 'hasAudio', BRANCH);
  return {
    voice,
    receive(requestId, text, extra = {}) {
      run(...names.map((n) => scope[n]), {request_id: requestId, text: [text], ...extra}, text, true, false);
    },
  };
}

// What HARTOS sends when (part of) a voiced message will not be said.
const told = (requestId, extra = {}) => ({request_id: requestId, action: 'TTS', voice_failed: true, ...extra});

beforeEach(() => {
  jest.useFakeTimers();
  try { window.localStorage.clear(); } catch (_) { /* no storage */ }
  clipPlayer._resetTtsClipPlayer();
});

afterEach(() => {
  jest.useRealTimers();
});

describe('a voiced message is left to its own voice, on no clock', () => {
  test('no clip for longer than 5 s: the page does not say it', () => {
    rememberOwnTurn('vf-turn-1');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-1', element: el});
    desktop.receive('vf-turn-1-intermediate-1', 'What is her name?', {voiced: true});
    jest.advanceTimersByTime(5001);
    expect(desktop.voice.spoken).toEqual([]);
    jest.advanceTimersByTime(30000);
    expect(desktop.voice.spoken).toEqual([]);
  });

  test('a clip that comes after 12 s still plays, and the page never says it', () => {
    rememberOwnTurn('vf-turn-2');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-2', element: el});
    desktop.receive('vf-turn-2-intermediate-1', 'What is her name?', {voiced: true});
    jest.advanceTimersByTime(12375);
    expect(clipPlayer.playTtsClip(el, '/tts/audio/q.wav?s=0',
      {requestId: 'vf-turn-2-intermediate-1', sentenceIndex: 0, sentenceFinal: true})).toBe('played');
    expect(clipPlayer.faceCameFor('vf-turn-2-intermediate-1')).toBe(true);
    jest.advanceTimersByTime(30000);
    expect(desktop.voice.spoken).toEqual([]);
    expect(el.played).toEqual(['/tts/audio/q.wav?s=0']);
  });

  test('told the whole message will not be said: the page says it, once', () => {
    rememberOwnTurn('vf-turn-3');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-3', element: el});
    desktop.receive('vf-turn-3-intermediate-1', 'What is her name?', {voiced: true});
    jest.advanceTimersByTime(2000);
    clipPlayer.voiceFailed(el, told('vf-turn-3-intermediate-1')); // the SSE copy
    clipPlayer.voiceFailed(el, told('vf-turn-3-intermediate-1')); // the WAMP copy
    expect(desktop.voice.spoken).toEqual(['What is her name?']);
    expect(clipPlayer.playTtsClip(el, '/tts/audio/late.wav',
      {requestId: 'vf-turn-3-intermediate-1'})).toBe('spoken-by-page');
  });

  test('told while an earlier message of the turn is heard: said after it, never over it', () => {
    rememberOwnTurn('vf-turn-4');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-4', element: el});
    clipPlayer.playTtsClip(el, '/tts/audio/first.wav', {requestId: 'vf-turn-4-intermediate-1'});
    desktop.receive('vf-turn-4-intermediate-2', 'And her age?', {voiced: true});
    expect(clipPlayer.voiceFailed(el, told('vf-turn-4-intermediate-2'))).toBe('queued');
    expect(desktop.voice.spoken).toEqual([]);
    el.finish();
    expect(desktop.voice.spoken).toEqual(['And her age?']);
  });

  test('told before its message came: the page says it when the message comes', () => {
    rememberOwnTurn('vf-turn-5');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-5', element: el});
    clipPlayer.voiceFailed(el, told('vf-turn-5-intermediate-1'));
    expect(desktop.voice.spoken).toEqual([]);
    desktop.receive('vf-turn-5-intermediate-1', 'What is her name?', {voiced: true});
    expect(desktop.voice.spoken).toEqual(['What is her name?']);
  });

  test("another device's voiced message: told or not, nothing is said here", () => {
    rememberOwnTurn('vf-turn-6');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-6', element: el});
    desktop.receive('tablet-turn-intermediate-1', 'What is her name?', {voiced: true});
    clipPlayer.voiceFailed(el, told('tablet-turn-intermediate-1'));
    jest.advanceTimersByTime(30000);
    expect(desktop.voice.spoken).toEqual([]);
  });
});

describe('a voiced message is told sentence by sentence (hartos-84 review)', () => {
  const ID = 'vf-turn-7-intermediate-1';

  test("sentence 1 told after sentence 0's clip: said in its place, sentence 2's clip after it", () => {
    rememberOwnTurn('vf-turn-7');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-7', element: el});
    desktop.receive(ID, 'Einstein was born in Ulm. He loved to play the violin. Light bends near the sun.',
      {voiced: true});
    expect(clipPlayer.playTtsClip(el, '/tts/audio/s0.wav?s=0',
      {requestId: ID, sentenceIndex: 0, sentenceFinal: false})).toBe('played');
    const one = told(ID, {sentence_index: 1, sentence_final: false, words: 'He loved to play the violin.'});
    expect(clipPlayer.voiceFailed(el, one)).toBe('queued');
    expect(clipPlayer.voiceFailed(el, one)).toBe('duplicate'); // the other transport's copy
    el.finish();
    expect(desktop.voice.spoken).toEqual(['He loved to play the violin.']);
    expect(clipPlayer.playTtsClip(el, '/tts/audio/s2.wav?s=2',
      {requestId: ID, sentenceIndex: 2, sentenceFinal: true})).toBe('queued');
    desktop.voice.finish();
    return Promise.resolve().then(() => {
      expect(el.played).toEqual(['/tts/audio/s0.wav?s=0', '/tts/audio/s2.wav?s=2']);
      expect(desktop.voice.spoken).toEqual(['He loved to play the violin.']);
    });
  });

  test('a later sentence told never makes the page say the whole message', () => {
    rememberOwnTurn('vf-turn-8');
    const el = audioElement();
    const id = 'vf-turn-8-intermediate-1';
    const desktop = page({currentTurn: 'vf-turn-8', element: el});
    desktop.receive(id, 'One. Two.', {voiced: true});
    clipPlayer.playTtsClip(el, '/tts/audio/a.wav?s=0', {requestId: id, sentenceIndex: 0, sentenceFinal: false});
    clipPlayer.voiceFailed(el, told(id, {sentence_index: 1, sentence_final: true, words: 'Two.'}));
    el.finish();
    clipPlayer.clipsUnreachable(el);
    jest.advanceTimersByTime(30000);
    expect(desktop.voice.spoken).toEqual(['Two.']);
  });

  test('a barge-in cut holds for a told sentence as for a clip', () => {
    rememberOwnTurn('vf-turn-9');
    const el = audioElement();
    const id = 'vf-turn-9-intermediate-1';
    const desktop = page({currentTurn: 'vf-turn-9', element: el});
    desktop.receive(id, 'One. Two.', {voiced: true});
    clipPlayer.playTtsClip(el, '/tts/audio/c.wav?s=0', {requestId: id, sentenceIndex: 0, sentenceFinal: false});
    clipPlayer.cutSpeakingTurn();
    expect(clipPlayer.voiceFailed(el, told(id, {sentence_index: 1, sentence_final: true, words: 'Two.'})))
      .toBe('cut');
    expect(desktop.voice.spoken).toEqual([]);
  });
});

describe('the push connection that carries clips is gone', () => {
  test('a voiced message still waiting is said by the page, once', () => {
    rememberOwnTurn('vf-turn-10');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-10', element: el});
    desktop.receive('vf-turn-10-intermediate-1', 'What is her name?', {voiced: true});
    clipPlayer.clipsUnreachable(el);
    clipPlayer.clipsUnreachable(el);
    expect(desktop.voice.spoken).toEqual(['What is her name?']);
    expect(clipPlayer.playTtsClip(el, '/tts/audio/late.wav',
      {requestId: 'vf-turn-10-intermediate-1'})).toBe('spoken-by-page');
  });

  test('a message whose clip already came is left to it', () => {
    rememberOwnTurn('vf-turn-11');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-turn-11', element: el});
    desktop.receive('vf-turn-11-intermediate-1', 'What is her name?', {voiced: true});
    clipPlayer.playTtsClip(el, '/tts/audio/q.wav', {requestId: 'vf-turn-11-intermediate-1'});
    clipPlayer.clipsUnreachable(el);
    expect(desktop.voice.spoken).toEqual([]);
  });
});

// ── the realtime service: where the tell and the drop reach the page ──────────

class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.closed = false;
    this.onopen = null;
    this.onerror = null;
    this.onmessage = null;
    FakeEventSource.instances.push(this);
  }

  addEventListener() {}

  close() { this.closed = true; }

  open() { if (this.onopen) this.onopen({}); }

  fail() { if (this.onerror) this.onerror({}); }

  message(payload, lastEventId = '') {
    if (this.onmessage) this.onmessage({data: JSON.stringify(payload), lastEventId});
  }
}
FakeEventSource.instances = [];

describe('the realtime service hands the tell and the drop to the page', () => {
  let realtimeService;
  beforeEach(() => {
    jest.resetModules();
    FakeEventSource.instances = [];
    global.EventSource = FakeEventSource;
    realtimeService = require('../../services/realtimeService').default;
  });

  test("a tell over SSE is its own 'voice_failed' event, never a 'tts' clip", () => {
    const got = {tts: [], failed: []};
    realtimeService.on('tts', (d) => got.tts.push(d));
    realtimeService.on('voice_failed', (d) => got.failed.push(d));
    realtimeService.setIdentity({userId: 'u1', token: null});
    const es = FakeEventSource.instances[0];
    es.open();
    es.message({request_id: 'r-intermediate-1', action: 'TTS', voice_failed: true,
      msg_id: 'r-intermediate-1:voice_failed'}, '1-1');
    expect(got.tts).toEqual([]);
    expect(got.failed.map((d) => d.request_id)).toEqual(['r-intermediate-1']);
  });

  test('the SSE stream failing with no other connection says the page is disconnected', () => {
    const states = [];
    realtimeService.on('disconnected', (s) => states.push(s));
    realtimeService.setIdentity({userId: 'u1', token: null});
    const es = FakeEventSource.instances[0];
    es.open();
    es.fail();
    expect(states).toEqual([expect.objectContaining({connected: false})]);
  });
});

// #194, owner 2026-12-08: "Goodnight, little one. Let's drift into a story
// together. when this played as first segment the typing was so fast i guess
// this is multi segment tts".  The typewriter types the row it is given at
// the page's `duration` (ChatMessageList: animatingMessageIndex === index &&
// duration > 0).  A voiced message set no duration of its own until the 5 s
// race, so for its first 5 s it typed at whatever an earlier reply had left
// there (live msg_1796729225244_qj2zpw: sentence 0 of 1.64 s, then 2.46 s,
// then 67.38 s; the whole text was typed while sentence 0 played).
describe('a voiced message types at its own pace from its first clip (#194)', () => {
  const words = 'Goodnight, little one. Let\'s drift into a story together. Once upon a time a small fox '
    + 'lived at the edge of a quiet wood, and every night she counted the stars before she slept.';
  const ownPace = Math.max(2, words.split(/\s+/).length / 2.5);

  test('its own duration is set when it comes, not 5 s later', () => {
    rememberOwnTurn('vf-pace-1');
    const durations = [];
    const desktop = page({currentTurn: 'vf-pace-1', element: audioElement(),
      setDuration: (v) => durations.push(v)});
    desktop.receive('vf-pace-1-intermediate-1', words, {voiced: true});
    expect(durations).toEqual([ownPace]);
    jest.advanceTimersByTime(5001);
    expect(durations).toEqual([ownPace]);   // the race does not set it again
  });

  test('its clips still play and the page still says nothing of it', () => {
    rememberOwnTurn('vf-pace-2');
    const el = audioElement();
    const desktop = page({currentTurn: 'vf-pace-2', element: el});
    desktop.receive('vf-pace-2-intermediate-1', words, {voiced: true});
    expect(clipPlayer.playTtsClip(el, '/tts/audio/a.wav?s=0',
      {requestId: 'vf-pace-2-intermediate-1', sentenceIndex: 0, sentenceFinal: false})).toBe('played');
    jest.advanceTimersByTime(30000);
    expect(desktop.voice.spoken).toEqual([]);
  });
});

// #383, live 2026-12-08 19:53: a send past the turn's speech bound went out
// with no `voiced` mark, so the page said it in its own voice and the turn's
// end said it again in another.  HARTOS now marks such a send voiced 'at_end'
// (crossbar_publish._send_voice): the turn's end says what still fits.  The
// page shows it and never says it, and does not wait for a clip of it, which
// never comes under its id (rv_383 B2).
describe("a send left to the turn's end ('at_end') is shown, never said here (#383)", () => {
  test('the page says nothing of it, even when the push connection drops', () => {
    rememberOwnTurn('ae-turn-1');
    const el = audioElement();
    const desktop = page({currentTurn: 'ae-turn-1', element: el});
    desktop.receive('ae-turn-1-intermediate-2', 'And her age?', {voiced: 'at_end'});
    jest.advanceTimersByTime(30000);
    expect(desktop.voice.spoken).toEqual([]);
    clipPlayer.clipsUnreachable(el);
    expect(desktop.voice.spoken).toEqual([]);
  });

  test('it types at its own pace when it comes', () => {
    rememberOwnTurn('ae-turn-2');
    const durations = [];
    const desktop = page({currentTurn: 'ae-turn-2', element: audioElement(),
      setDuration: (v) => durations.push(v)});
    desktop.receive('ae-turn-2-intermediate-1', 'And her age?', {voiced: 'at_end'});
    expect(durations).toEqual([2]);
    jest.advanceTimersByTime(5001);
    expect(durations).toEqual([2]);
  });

  test("the turn's end clip still plays, once", () => {
    rememberOwnTurn('ae-turn-3');
    const el = audioElement();
    const desktop = page({currentTurn: 'ae-turn-3', element: el});
    desktop.receive('ae-turn-3-intermediate-2', 'And her age?', {voiced: 'at_end'});
    expect(clipPlayer.playTtsClip(el, '/tts/audio/end.wav', {requestId: 'ae-turn-3'}))
      .toBe('played');
    expect(el.played).toEqual(['/tts/audio/end.wav']);
    expect(desktop.voice.spoken).toEqual([]);
  });
});
