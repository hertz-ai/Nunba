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
 *   - a mic the page opened tells the server to end utterances at a pause.
 *
 * OPEN_MIC_DEMOPAGE=<path> runs the same tests against another copy of
 * Demopage.js (a mutant) to show they fail there.
 */
const fs = require('fs');
const path = require('path');

const {
  openSttLink, sttConfigMessage, micTurnText, MIC_STOPPED_CUE, STT_RECONNECT_DELAYS_MS,
  agentVoiceTailMs, hearsAgentVoice,
} = require('../../hooks/useSpeechRecognition');

const PAGE = process.env.OPEN_MIC_DEMOPAGE
  || path.join(__dirname, '..', '..', 'pages', 'Demopage.js');
const SRC = fs.readFileSync(PAGE, 'utf8');
// The page's mic frame size, read from the page so it cannot drift.
const MIC_FRAME_SAMPLES = Number(SRC.match(/const MIC_FRAME_SAMPLES = (\d+);/)[1]);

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
  say(text, isFinal) { if (this.onmessage) this.onmessage({data: JSON.stringify({text, is_final: isFinal})}); }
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
  'notAddressed', 'setInputMessage', 'setLiveHeard', 'handleSendRef', 'openSttLink', 'sttConfigMessage',
  'recognitionRef', 'setIsRecording', 'micBusyRef', 'pushNotification', 'MIC_STOPPED_CUE',
  'ttsActiveRef', 'agentVoiceEndedAtRef', 'agentVoiceTailMs', 'hearsAgentVoice'];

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
    recognitionRef: {current: null},
    micBusyRef: {current: true},
  };
  const values = {
    fetch: async () => ({ok: true, json: async () => ({url: 'ws://127.0.0.1:8005'})}),
    navigator: {mediaDevices: {getUserMedia: async () => audio.stream}},
    window: {AudioContext: audio.AudioContext},
    effectiveUserId: userId,
    micTurnText,
    MIC_FRAME_SAMPLES,
    notAddressed: () => {},
    setInputMessage: (v) => page.composer.push(v),
    setLiveHeard: (v) => page.live.push(v),
    // The mic's sends carry their own words; any other send takes the box.
    handleSendRef: {current: (how) => page.sent.push(
      how && typeof how.text === 'string' ? how.text : page.composer[page.composer.length - 1])},
    openSttLink,
    sttConfigMessage,
    recognitionRef: page.recognitionRef,
    setIsRecording: (v) => page.recording.push(v),
    micBusyRef: page.micBusyRef,
    pushNotification: (n) => page.toasts.push(n),
    MIC_STOPPED_CUE,
    ttsActiveRef: {current: false},
    agentVoiceEndedAtRef: {current: null},
    agentVoiceTailMs,
    hearsAgentVoice,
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
    jest.advanceTimersByTime(500);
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

// The page's unmount effect, cut out of Demopage.js and run with a fake
// useEffect; returns what React would call when the page goes away.
function leavePage(page, {nativeOn = false, nativeStop = null} = {}) {
  const effect = cut(SRC, '// Leaving the page closes its mic', '// ── Wake word');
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

  test('a browser recogniser is aborted with its handlers cleared, so its last words are not sent', () => {
    // rv_6e20 N1 on aa66cae8: abort() fires onend, and Demopage's onend sends
    // a final heard in the last second. A page that is gone must send nothing.
    const page = chatPage();
    const sent = [];
    const recogniser = {
      onresult: () => sent.push('result'),
      onend: () => sent.push('end'),
      onerror: () => sent.push('error'),
      abort: jest.fn(function abort() {
        if (this.onresult) this.onresult();
        if (this.onend) this.onend();
      }),
    };
    page.recognitionRef.current = recogniser;
    leavePage(page)();
    expect(recogniser.abort).toHaveBeenCalledTimes(1);
    expect(sent).toEqual([]);
    expect(page.recognitionRef.current).toBe(null);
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
