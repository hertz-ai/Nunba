/**
 * The chat page's own mic stops cleanly and says so when its socket is gone.
 *
 * Owner 2026-11-24: the chat mic's speech socket died at 14:39, the button
 * kept showing Stop, nothing reconnected, and everything said from 15:00 to
 * 15:06 was lost.  Since c89714b1 the page's mic (Demopage
 * _useStreamingWhisper) streams through the shared link
 * (useSpeechRecognition.openSttLink).  rv_c897 found that what the PAGE does
 * on the link's give-up and on stop was pinned only by reading its source.
 *
 * Here the page's real _useStreamingWhisper is cut out of Demopage.js and
 * RUN, with the real link, fake sockets, a fake microphone and fake timers:
 *   - a socket that closes and does not come back stops the microphone,
 *     turns the button off, frees the mic for the next start, and tells the
 *     person;
 *   - Stop asks the server for the last words, sends what they were, closes,
 *     and never reconnects or warns;
 *   - a signed-in person's id labels their voice window, a guest sends none;
 *   - a mic the page opened tells the server to end utterances at a pause;
 *   - both tiers open the mic with the same constraint, and the browser
 *     recogniser hears that mic's track, which stops with it (#361).
 *
 * OPEN_MIC_DEMOPAGE=<path> runs the same tests against another copy of
 * Demopage.js (a mutant) to show they fail there.
 */
const {
  openSttLink, sttConfigMessage, micOf, micTurnText, MIC_STOPPED_CUE, STT_RECONNECT_DELAYS_MS,
} = require('../../hooks/useSpeechRecognition');

const fs = require('fs');
const path = require('path');


const PAGE = process.env.OPEN_MIC_DEMOPAGE
  || path.join(__dirname, '..', '..', 'pages', 'Demopage.js');
const SRC = fs.readFileSync(PAGE, 'utf8');
// The page's mic frame size and mic constraint, read from the page so they
// cannot drift.
const MIC_FRAME_SAMPLES = Number(SRC.match(/const MIC_FRAME_SAMPLES = (\d+);/)[1]);
// eslint-disable-next-line no-new-func
const MIC_CONSTRAINTS = new Function(`return ${SRC.match(/const MIC_CONSTRAINTS = (\{[^}]*\});/)[1]}`)();

function cut(src, start, end) {
  const a = src.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = src.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return src.slice(a, b);
}

let sockets = [];

class FakeSocket {
  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    sockets.push(this);
  }
  open() { this.readyState = 1; if (this.onopen) this.onopen(); }
  serverClose(code = 1011, reason = 'keepalive ping timeout') {
    this.readyState = 3;
    if (this.onclose) this.onclose({code, reason});
  }
  // A browser drops what arrives once its socket is closing or closed.
  say(text, isFinal) {
    if (this.readyState === 1 && this.onmessage) this.onmessage({data: JSON.stringify({text, is_final: isFinal})});
  }
  // The server: this flush is done (after its final, if it had words).
  flushed() { if (this.readyState === 1 && this.onmessage) this.onmessage({data: JSON.stringify({flushed: true})}); }
  send(data) { this.sent.push(data); }
  close() { this.readyState = 3; if (this.onclose) this.onclose({code: 1000, reason: ''}); }
}
FakeSocket.OPEN = 1;

const controls = (sock) => sock.sent.filter((d) => typeof d === 'string').map((s) => JSON.parse(s));

// The page's microphone and audio graph, recording what was torn down.
function fakeAudio() {
  const audio = {tracks: [{stop: jest.fn()}], processor: null, source: null, ctx: null};
  audio.stream = {getTracks: () => audio.tracks};
  audio.AudioContext = class {
    constructor() { this.sampleRate = 16000; this.destination = {}; this.close = jest.fn(); audio.ctx = this; }
    createMediaStreamSource() { audio.source = {connect: jest.fn(), disconnect: jest.fn()}; return audio.source; }
    createScriptProcessor() {
      audio.processor = {connect: jest.fn(), disconnect: jest.fn(), onaudioprocess: null};
      return audio.processor;
    }
  };
  return audio;
}

const NAMES = ['fetch', 'navigator', 'window', 'effectiveUserId', 'micTurnText', 'MIC_FRAME_SAMPLES',
  'MIC_CONSTRAINTS', 'notAddressed', 'setInputMessage', 'setLiveHeard', 'handleSendRef', 'openSttLink',
  'sttConfigMessage', 'micOf', 'recognitionRef', 'setIsRecording', 'micBusyRef', 'pushNotification',
  'MIC_STOPPED_CUE'];

// The page's state, stubbed; `start()` runs the page's own function.
function chatPage({userId = '42'} = {}) {
  const audio = fakeAudio();
  const page = {
    audio,
    composer: [],
    live: [],
    sent: [],
    recording: [],
    toasts: [],
    asked: [],
    recognitionRef: {current: null},
    micBusyRef: {current: true},
  };
  const values = {
    fetch: async () => ({ok: true, json: async () => ({url: 'ws://127.0.0.1:8005'})}),
    navigator: {mediaDevices: {getUserMedia: async (constraints) => {
      page.asked.push(constraints);
      return audio.stream;
    }}},
    window: {AudioContext: audio.AudioContext},
    effectiveUserId: userId,
    micTurnText,
    MIC_FRAME_SAMPLES,
    MIC_CONSTRAINTS,
    notAddressed: () => {},
    setInputMessage: (v) => page.composer.push(v),
    setLiveHeard: (v) => page.live.push(v),
    // The mic's sends carry their own words; any other send takes the box.
    handleSendRef: {current: (how) => page.sent.push(
      how && typeof how.text === 'string' ? how.text : page.composer[page.composer.length - 1])},
    openSttLink,
    sttConfigMessage,
    micOf,
    recognitionRef: page.recognitionRef,
    setIsRecording: (v) => page.recording.push(v),
    micBusyRef: page.micBusyRef,
    pushNotification: (n) => page.toasts.push(n),
    MIC_STOPPED_CUE,
  };
  const tier = cut(SRC, 'const _useStreamingWhisper = async () => {', 'const _useWebSpeech = () => {');
  // eslint-disable-next-line no-new-func
  const useStreamingWhisper = new Function(...NAMES, `${tier}\nreturn _useStreamingWhisper;`)(
    ...NAMES.map((n) => values[n]));
  page.start = useStreamingWhisper;
  return page;
}

beforeAll(() => { global.WebSocket = FakeSocket; });

beforeEach(() => {
  sockets = [];
  jest.useFakeTimers();
  jest.spyOn(console, 'warn').mockImplementation(() => {});
});

afterEach(() => {
  jest.useRealTimers();
  console.warn.mockRestore();
});

const started = async (page) => {
  const ok = await page.start();
  expect(ok).toBe(true);
  expect(sockets).toHaveLength(1);
  sockets[0].open();
  return page;
};

describe('the chat page mic', () => {
  test('a socket that does not come back stops the mic and tells the person', async () => {
    const page = await started(chatPage());
    expect(page.recording).toEqual([true]);

    sockets[0].serverClose();
    for (const delay of STT_RECONNECT_DELAYS_MS) {
      jest.advanceTimersByTime(delay);
      sockets[sockets.length - 1].serverClose(1006, '');
    }

    expect(page.recording).toEqual([true, false]);
    expect(page.toasts).toEqual([{type: 'warning', message: MIC_STOPPED_CUE}]);
    expect(page.audio.tracks[0].stop).toHaveBeenCalled();
    expect(page.audio.processor.disconnect).toHaveBeenCalled();
    expect(page.audio.ctx.close).toHaveBeenCalled();
    expect(page.micBusyRef.current).toBe(false);
    expect(page.recognitionRef.current).toBe(null);
    jest.advanceTimersByTime(60000);
    expect(sockets).toHaveLength(1 + STT_RECONNECT_DELAYS_MS.length);
  });

  test('a socket that comes back keeps the mic on, with no warning', async () => {
    const page = await started(chatPage());
    sockets[0].serverClose();
    jest.advanceTimersByTime(STT_RECONNECT_DELAYS_MS[0]);
    sockets[1].open();
    expect(page.recording).toEqual([true]);
    expect(page.toasts).toEqual([]);
    expect(page.audio.tracks[0].stop).not.toHaveBeenCalled();
  });

  test('Stop asks for the last words, sends them, and never reconnects or warns', async () => {
    const page = await started(chatPage());
    page.recognitionRef.current.stop();
    expect(controls(sockets[0])).toContainEqual({control: 'final'});
    expect(page.audio.tracks[0].stop).toHaveBeenCalled();

    sockets[0].say('hello there', true);
    sockets[0].flushed();
    expect(page.sent).toEqual(['hello there']);
    expect(page.recording).toEqual([true, false]);

    jest.advanceTimersByTime(60000);
    expect(sockets).toHaveLength(1);
    expect(page.toasts).toEqual([]);
  });

  test('a signed-in person labels their voice window; a guest sends no id', async () => {
    await started(chatPage({userId: '42'}));
    expect(sockets[0].url).toBe('ws://127.0.0.1:8005?user_id=42');
    sockets = [];
    await started(chatPage({userId: 'guest'}));
    expect(sockets[0].url).toBe('ws://127.0.0.1:8005');
  });

  test('the server saying why nothing was heard reaches the person once, never as words', async () => {
    // whisper_tool sends {"notice"} when it cannot hear the person yet (the
    // voice model is still downloading, or none for their language fits this
    // computer), on every pause (coordinator #284).
    const notice = 'The voice model is still downloading. Speech will be heard once it is ready.';
    const page = await started(chatPage());
    sockets[0].onmessage({data: JSON.stringify({notice})});
    sockets[0].onmessage({data: JSON.stringify({notice})});
    jest.advanceTimersByTime(2000);

    expect(page.toasts).toEqual([{type: 'info', message: notice}]);
    expect(page.composer).toEqual([]);
    expect(page.sent).toEqual([]);
    expect(page.recording).toEqual([true]);   // the mic stays on

    // Once words are heard, a later notice is news again.
    sockets[0].say('hello there', true);
    jest.advanceTimersByTime(2000);
    sockets[0].onmessage({data: JSON.stringify({notice})});
    expect(page.sent).toEqual(['hello there']);
    expect(page.toasts).toEqual([{type: 'info', message: notice}, {type: 'info', message: notice}]);
  });

  test('the mic, however it was started, asks the server to end utterances at a pause', async () => {
    // One mic (owner 2026-11-29): a button-started mic used to send a bare
    // config and wait for Stop to end its one utterance.
    await started(chatPage());
    expect(controls(sockets[0])[0]).toEqual({type: 'config', continuous: true});
  });
});

// Owner 12-03: the 1 s pause counts between words as the server gives them
// during live transcription, interim words included (C14).
describe('the chat page mic sends 1 s after the last words heard', () => {
  test('1 s counts from the last words', async () => {
    const page = await started(chatPage());
    sockets[0].say('I want', true);
    jest.advanceTimersByTime(800);
    sockets[0].say('the red', false);
    jest.advanceTimersByTime(1500);
    expect(page.sent).toEqual([]);
    sockets[0].say('the red ball', true);
    jest.advanceTimersByTime(999);
    expect(page.sent).toEqual([]);
    jest.advanceTimersByTime(1);
    expect(page.sent).toEqual(['I want the red ball']);
  });

  test('words waiting when the socket drops mid-utterance are sent after it comes back', async () => {
    const page = await started(chatPage());
    sockets[0].say('I want', true);
    sockets[0].say('the red', false);
    sockets[0].serverClose();
    jest.advanceTimersByTime(STT_RECONNECT_DELAYS_MS[0]);
    sockets[1].open();
    jest.advanceTimersByTime(1000);
    expect(page.sent).toEqual(['I want']);
  });

  test('Stop with an interim pending sends the whole utterance', async () => {
    const page = await started(chatPage());
    sockets[0].say('I want', true);
    sockets[0].say('the red', false);
    page.recognitionRef.current.stop();
    sockets[0].say('the red ball', true);
    sockets[0].flushed();
    expect(page.sent).toEqual(['I want the red ball']);
  });
});

// rv_9403 F2 (hartos-84): Stop closed the speech socket 500 ms after asking for
// the last words.  A final that carries a second voice needs 0.36-0.62 s for
// who-spoke-when alone on an iGPU or CPU, so the close beat it and the last
// words were lost.  The server ends every flush with {flushed: true}, after the
// flush's final (HARTOS a255b25eb); Stop closes on that, or when the socket
// ends, never on a timer.
describe('Stop keeps the speech socket until the server says the flush is done', () => {
  test('a final 700 ms after Stop is sent, and the socket closes on the marker after it', async () => {
    const page = await started(chatPage());
    page.recognitionRef.current.stop();
    jest.advanceTimersByTime(700);
    sockets[0].say('the red ball', true);
    expect(sockets[0].readyState).toBe(1);
    sockets[0].flushed();
    expect(page.sent).toEqual(['the red ball']);
    expect(page.recording).toEqual([true, false]);
    expect(sockets[0].readyState).toBe(3);
  });

  test('a final 100 ms after Stop closes at once, with no added wait', async () => {
    const page = await started(chatPage());
    page.recognitionRef.current.stop();
    jest.advanceTimersByTime(100);
    sockets[0].say('ball', true);
    sockets[0].flushed();
    expect(page.sent).toEqual(['ball']);
    expect(sockets[0].readyState).toBe(3);
  });

  test('an empty flush closes on the marker and leaves nothing open', async () => {
    const page = await started(chatPage());
    page.recognitionRef.current.stop();
    sockets[0].flushed();
    expect(sockets[0].readyState).toBe(3);
    expect(page.recording).toEqual([true, false]);
    jest.advanceTimersByTime(60000);
    expect(page.sent).toEqual([]);
    expect(sockets).toHaveLength(1);
    expect(page.toasts).toEqual([]);
  });

  test('a pause final still decoding when Stop is pressed does not close the socket before the marker', async () => {
    const page = await started(chatPage());
    sockets[0].say('I want', false);
    page.recognitionRef.current.stop();
    jest.advanceTimersByTime(300);
    sockets[0].say('I want', true);            // the pause's own final
    jest.advanceTimersByTime(400);
    expect(sockets[0].readyState).toBe(1);
    sockets[0].say('the red ball', true);      // the flush's final, 700 ms in
    sockets[0].flushed();
    expect(page.sent).toEqual(['I want the red ball']);
    expect(sockets[0].readyState).toBe(3);
  });

  test('a socket that ends while Stop waits ends the stop at once, with no reconnect or warning', async () => {
    const page = await started(chatPage());
    sockets[0].say('hello', true);
    page.recognitionRef.current.stop();
    sockets[0].serverClose(1006, '');
    expect(page.sent).toEqual(['hello']);
    expect(page.recording).toEqual([true, false]);
    jest.advanceTimersByTime(60000);
    expect(sockets).toHaveLength(1);
    expect(page.toasts).toEqual([]);
  });
});

// The page's unmount effect, cut out of Demopage.js and run with a fake
// useEffect; returns what React would call when the page goes away.
function leavePage(page, {nativeOn = false, nativeStop = null} = {}) {
  const effect = cut(SRC, '// Leaving the page closes its mic', '// ── Clipboard fetch');
  let cleanup = null;
  const names = ['useEffect', 'recognitionRef', 'nativeMicActiveRef', 'window'];
  // eslint-disable-next-line no-new-func
  new Function(...names, effect)(
    (fn) => { cleanup = fn(); },
    page.recognitionRef,
    {current: nativeOn},
    nativeStop ? {pywebview: {api: {native_mic_stop: nativeStop}}} : {},
  );
  if (typeof cleanup !== 'function') throw new Error('Demopage unmount effect returned no cleanup');
  return cleanup;
}

// The microphone the browser tier asks for: what it was asked with and the
// track it gives, or its refusal (as macOS WKWebView refuses getUserMedia,
// NotAllowedError), at once or when the test answers.
function micStub({answerLater = false, refuse = false} = {}) {
  const mic = {asked: [], track: {kind: 'audio', stop: jest.fn()}, answer: () => {}};
  mic.stream = {getTracks: () => [mic.track], getAudioTracks: () => [mic.track]};
  const given = () => (refuse
    ? Promise.reject(Object.assign(new Error('Permission denied'), {name: 'NotAllowedError'}))
    : Promise.resolve(mic.stream));
  mic.getUserMedia = (constraints) => {
    mic.asked.push(constraints);
    if (!answerLater) return given();
    return new Promise((resolve) => { mic.answer = () => resolve(given()); });
  };
  return mic;
}

// The browser tier: the page's own _useWebSpeech over a recogniser that
// behaves as the Web Speech spec says (abort() and stop() fire 'end').
// `starts` holds what each start() was given.  `refusesTrack`: start(track)
// throws, as Chromium's does for a track that is not live (InvalidStateError).
function browserMic(page, mic = micStub(), {refusesTrack = false} = {}) {
  let rec = null;
  class FakeRecognition {
    constructor() { rec = this; this.aborted = 0; this.starts = []; }
    start(...args) {
      this.starts.push(args);
      if (refusesTrack && args.length > 0) {
        throw Object.assign(new Error('The track is not live'), {name: 'InvalidStateError'});
      }
    }
    abort() { this.aborted += 1; if (this.onend) this.onend(); }
    stop() { if (this.onend) this.onend(); }
  }
  const values = {
    navigator: {mediaDevices: {getUserMedia: mic.getUserMedia}},
    window: {SpeechRecognition: FakeRecognition},
    localStorage: {getItem: () => 'en'},
    _sttLangMap: {en: 'en-US'},
    _useNativeMic: () => { throw new Error('native mic not expected'); },
    micTurnText,
    MIC_CONSTRAINTS,
    setLiveHeard: (v) => page.live.push(v),
    setIsRecording: (v) => page.recording.push(v),
    handleSendRef: {current: (how) => page.sent.push(how && how.text)},
    recognitionRef: page.recognitionRef,
    micBusyRef: page.micBusyRef,
  };
  const names = Object.keys(values);
  const tier = cut(SRC, 'const _useWebSpeech = () => {', '// Tier cascade:');
  // eslint-disable-next-line no-new-func
  new Function(...names, `${tier}\nreturn _useWebSpeech;`)(...names.map((n) => values[n]))();
  return rec;
}

const hears = (rec, text) => rec.onresult(
  {resultIndex: 0, results: [Object.assign([{transcript: text}], {isFinal: true})]});

const flush = async () => { for (let i = 0; i < 20; i += 1) await Promise.resolve(); };

// The page's own start-up poll (it opens the mic once speech recognition is
// ready), with the server answering "stt ready".
function startupPoll({answerLater = false} = {}) {
  const poll = {fetches: 0, micStarts: 0, toasts: [], answer: null, leave: null};
  const ready = {ok: true, json: async () => ({steps: {stt: {status: 'ready'}}, phase: 'running'})};
  const values = {
    useRef: (v) => ({current: v}),
    useEffect: (fn) => { poll.leave = fn(); },
    fetch: () => {
      poll.fetches += 1;
      if (!answerLater) return Promise.resolve(ready);
      return new Promise((resolve) => { poll.answer = () => resolve(ready); });
    },
    isRecording: false,
    handleStartRef: {current: () => { poll.micStarts += 1; }},
    pushNotification: (n) => poll.toasts.push(n),
    OPEN_MIC_CUE: 'mic on',
    CAPABILITY_LABELS: {},
  };
  const names = Object.keys(values);
  const effect = cut(SRC, 'const announcedCapsRef = useRef(new Set());',
    '// Retry agent fetch when backend');
  // eslint-disable-next-line no-new-func
  new Function(...names, effect)(...names.map((n) => values[n]));
  if (typeof poll.leave !== 'function') throw new Error('start-up poll returned no cleanup');
  return poll;
}

describe('the chat page going away', () => {
  // Owner 2026-11-30 ~01:45 IST: "multiple audio played simultaneoiusly wtf".
  // /local and /agents/:name mount separate Demopages (Agent has a key per
  // route) and the new one opens its own mic, so the page that goes away must
  // close its own, the way the shared hook does on unmount: no last words, no
  // reconnect, nothing sent from a page that is gone.
  test('leaving the page closes its mic and leaves nothing listening or sending', async () => {
    const page = await started(chatPage());
    sockets[0].say('hello there', true);      // words waiting for the 1 s send

    leavePage(page)();

    expect(sockets[0].readyState).toBe(3);
    expect(controls(sockets[0])).not.toContainEqual({control: 'final'});
    expect(page.audio.tracks[0].stop).toHaveBeenCalled();
    expect(page.audio.processor.disconnect).toHaveBeenCalled();
    expect(page.audio.ctx.close).toHaveBeenCalled();
    expect(page.recognitionRef.current).toBe(null);

    jest.advanceTimersByTime(60000);
    expect(page.sent).toEqual([]);            // the gone page sends no turn
    expect(sockets).toHaveLength(1);          // and never reconnects
    expect(page.toasts).toEqual([]);
  });

  test('after the old page leaves, the new page is the only one listening', async () => {
    const oldPage = await started(chatPage());
    leavePage(oldPage)();

    const newPage = chatPage();
    expect(await newPage.start()).toBe(true);
    sockets[1].open();

    expect(sockets.filter((s) => s.readyState === 1)).toEqual([sockets[1]]);
    sockets[1].say('hello', true);
    jest.advanceTimersByTime(2000);
    expect(newPage.sent).toEqual(['hello']);
    expect(oldPage.sent).toEqual([]);
  });

  test('a browser mic that heard words and stays sends them after the pause', () => {
    const page = chatPage();
    const rec = browserMic(page);
    hears(rec, 'next one');
    jest.advanceTimersByTime(1000);
    expect(page.sent).toEqual(['next one']);
  });

  test('a page that leaves within a second of hearing words sends nothing, the waiting send included', () => {
    // rv_6e20 on aa66cae8 (N1) and on 1e96c148: the browser recogniser's
    // abort() fires onend, which sends a final heard in the last second; and
    // the 1 s auto-send timer armed by that final fires after the page is gone
    // (reviewer's run: heard at 7 ms, left at 219 ms, sent at 1015 ms).
    const page = chatPage();
    const rec = browserMic(page);
    hears(rec, 'next one');
    jest.advanceTimersByTime(200);
    leavePage(page)();
    expect(rec.aborted).toBe(1);
    jest.advanceTimersByTime(5000);
    expect(page.sent).toEqual([]);
    expect(page.recognitionRef.current).toBe(null);
  });

  test('a page that leaves before its start-up check opens no mic', async () => {
    // rv_6e20 (older than both commits): the start-up poll's first check, 4 s
    // in, was never cleared, so a page left before it still opened a mic that
    // nothing closed.
    const poll = startupPoll();
    jest.advanceTimersByTime(1000);
    poll.leave();
    jest.advanceTimersByTime(20000);
    await flush();
    expect(poll.fetches).toBe(0);
    expect(poll.micStarts).toBe(0);
  });

  test('a start-up check still in flight when the page leaves opens no mic', async () => {
    const poll = startupPoll({answerLater: true});
    jest.advanceTimersByTime(3000);
    expect(poll.fetches).toBe(1);
    poll.leave();
    poll.answer();
    await flush();
    expect(poll.micStarts).toBe(0);
    expect(poll.toasts).toEqual([]);
  });

  test('a page that stays opens its mic once speech recognition is ready', async () => {
    const poll = startupPoll();
    jest.advanceTimersByTime(3000);
    await flush();
    expect(poll.micStarts).toBe(1);
    jest.advanceTimersByTime(4000);
    await flush();
    expect(poll.micStarts).toBe(1);
  });

  test('a page that leaves while the browser mic opens starts no recogniser and stops the mic (#361)', async () => {
    const page = chatPage();
    const mic = micStub({answerLater: true});
    const rec = browserMic(page, mic);
    await flush();                             // the mic is asked for, not yet given
    leavePage(page)();
    mic.answer();
    await flush();
    expect(rec.starts).toEqual([]);
    expect(mic.track.stop).toHaveBeenCalled();
    expect(page.recognitionRef.current).toBe(null);
  });

  test('Stop pressed while the browser mic opens starts no recogniser and stops the mic (#361)', async () => {
    const page = chatPage();
    const mic = micStub({answerLater: true});
    const rec = browserMic(page, mic);
    await flush();                             // the mic is asked for, not yet given
    page.recognitionRef.current.stop();
    mic.answer();
    await flush();
    expect(rec.starts).toEqual([]);
    expect(mic.track.stop).toHaveBeenCalled();
  });

  // The tier's fallback (rv_361page F1).  macOS WKWebView refuses getUserMedia, so this start
  // is the only one there; its 'not-allowed' error is what hands over to the native mic.
  test('a mic this tier may not open: the recogniser starts once, with no track (#361)', async () => {
    const page = chatPage();
    const mic = micStub({refuse: true});
    const rec = browserMic(page, mic);
    await flush();
    expect(rec.starts).toEqual([[]]);
    expect(page.recognitionRef.current).toBe(rec);
  });

  test('a page that leaves while the mic is asked for, which is then refused, starts nothing (#361)', async () => {
    const page = chatPage();
    const mic = micStub({answerLater: true, refuse: true});
    const rec = browserMic(page, mic);
    await flush();                             // the mic is asked for, not yet answered
    leavePage(page)();
    mic.answer();
    await flush();
    expect(rec.starts).toEqual([]);
    expect(page.recognitionRef.current).toBe(null);
  });

  test('a recogniser that refuses the track: the track is stopped and it starts with no track (#361)', async () => {
    const page = chatPage();
    const mic = micStub();
    const rec = browserMic(page, mic, {refusesTrack: true});
    await flush();
    expect(rec.starts).toEqual([[mic.track], []]);
    expect(mic.track.stop).toHaveBeenCalledTimes(1);
  });

  test("the browser mic's track stops when the recogniser ends and when the page leaves (#361)", async () => {
    const ended = chatPage();
    const endedMic = micStub();
    const rec = browserMic(ended, endedMic);
    await flush();
    rec.stop();                                // stop() fires 'end'
    expect(endedMic.track.stop).toHaveBeenCalled();

    const left = chatPage();
    const leftMic = micStub();
    browserMic(left, leftMic);
    await flush();
    leavePage(left)();
    expect(leftMic.track.stop).toHaveBeenCalled();
  });

  test('the native mic is stopped and its words are not sent', async () => {
    const page = chatPage();
    const nativeStop = jest.fn(() => Promise.resolve('words in flight'));
    leavePage(page, {nativeOn: true, nativeStop})();
    expect(nativeStop).toHaveBeenCalledTimes(1);
    await Promise.resolve();
    expect(page.sent).toEqual([]);
    expect(page.composer).toEqual([]);
  });
});

// The page's audio context closing as a browser's does (Web Audio spec):
// close() marks it closed at once and returns a promise; close() on a closed
// one returns a promise that REJECTS, which a try/catch around the call never
// sees.  Returns the rejected promises, each marked once a handler is on it.
function closesLikeABrowser(ctx) {
  const rejected = [];
  ctx.state = 'running';
  ctx.close = jest.fn(() => {
    if (ctx.state === 'closed') {
      const message = 'Cannot close a closed AudioContext.';
      const p = Promise.reject(new Error(message));
      const entry = {p, message, handled: false};
      const then = p.then.bind(p);
      // .catch and .finally go through .then, so this sees every handler.
      p.then = (...args) => { entry.handled = true; return then(...args); };
      rejected.push(entry);
      return p;
    }
    ctx.state = 'closed';
    return Promise.resolve();
  });
  return rejected;
}

// The rejections nothing handled; then handles them all, so a failing run
// ends here and not as a stray rejection in the next test.
function unhandledCloses(rejected) {
  const left = rejected.filter((r) => !r.handled).map((r) => r.message);
  rejected.forEach((r) => r.p.catch(() => {}));
  return left;
}

describe('the chat page mic stopped a second time', () => {
  // Build #24, 12-03 20:18:58 IST (avatar-lowvram): turning the open mic off
  // on an agent's page raised the red pill "Something went wrong" with
  // "Unhandled rejection: Cannot close a closed AudioContext."  Stop leaves
  // the page's mic in recognitionRef, so the page going away (opening another
  // agent) or a second Stop runs the same stopAudio again.
  test('Stop, then the page going away, closes the audio once and raises nothing', async () => {
    const page = await started(chatPage());
    const rejected = closesLikeABrowser(page.audio.ctx);

    page.recognitionRef.current.stop();
    leavePage(page)();

    expect(unhandledCloses(rejected)).toEqual([]);
    expect(page.audio.ctx.close).toHaveBeenCalledTimes(1);
  });

  test('Stop pressed twice closes the audio once and raises nothing', async () => {
    const page = await started(chatPage());
    const rejected = closesLikeABrowser(page.audio.ctx);

    const mic = page.recognitionRef.current;
    mic.stop();
    mic.stop();

    expect(unhandledCloses(rejected)).toEqual([]);
    expect(page.audio.ctx.close).toHaveBeenCalledTimes(1);
  });
});

// Owner 12-08: "always on and have AEC from mic line", "no agent speaking
// echoing into the mic (system line audio cancellation)".  Both tiers open the
// mic with one constraint: echoCancellation 'all' takes everything this device
// plays off the mic, with the system's own output as the reference (#361).
const SPEECH_MIC = {echoCancellation: 'all', noiseSuppression: true, autoGainControl: true, sampleRate: 16000};

describe('both speech tiers open the mic on the system line (#361)', () => {
  test('R3: the Whisper tier and the browser recogniser ask for the same mic, cancelling all the device plays', async () => {
    const whisper = await started(chatPage());
    const browser = chatPage();
    const mic = micStub();
    browserMic(browser, mic);
    await flush();
    expect(whisper.asked).toEqual([{audio: SPEECH_MIC}]);
    expect(mic.asked).toEqual([{audio: SPEECH_MIC}]);
  });

  test('R2b: the browser recogniser hears the track opened with that constraint', async () => {
    const page = chatPage();
    const mic = micStub();
    const rec = browserMic(page, mic);
    await flush();
    expect(rec.starts).toEqual([[mic.track]]);
    expect(page.recording).toEqual([true]);
  });
});
