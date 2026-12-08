/**
 * The chat page's mic never sends what it hears while the agent's own voice
 * plays on this page, nor for a short tail after it stops (#289).
 *
 * Live 2026-11-26 on build #5 (agent 95568353503): the page's mic went deaf
 * at about 10:18:05 while the agent spoke, then for a 112.4 s reply from
 * 10:18:57.6.  Nothing reached the speech server until the reply ended at
 * about 10:20:50.  At 10:20:51.25 the server decoded a final of 8.448 s
 * (33 frames of 256 ms): about 28 frames of room audio it had held since the
 * mic went deaf, plus the frames sent the instant the voice stopped.
 * Whisper made 'Mm-hmm' of it, and the open mic sent that to the agent being
 * created as the parent's answer.  The gate (Demopage _useStreamingWhisper,
 * fed by ttsActiveRef) opened the instant playback stopped, and the
 * utterance held from before the voice stayed open across it.
 *
 * Now:
 *  - the gate stays shut for a tail after the voice stops: the frame being
 *    captured plus the latencies the audio graph reports, read from the live
 *    graph and logged at each stop (useSpeechRecognition.agentVoiceTailMs,
 *    hearsAgentVoice);
 *  - nothing ends the utterance the server holds when the voice starts (C3,
 *    12-03).  Until then the page sent the marker a stop sends
 *    ({control:'final'}) there, so a word the room said in the last second
 *    before the voice was a turn of its own, apart from the answer given
 *    right after the tail.  No frame goes out over the voice or its tail, so
 *    the stream holds no pause there and the server's own pause decides.
 *
 * The page's real _useStreamingWhisper and the render-body lines that feed
 * the gate are cut out of Demopage.js and RUN, with the real speech link,
 * fake sockets, a fake microphone and fake timers.
 */
const fs = require('fs');
const path = require('path');

const {
  openSttLink, sttConfigMessage, micOf, micTurnText, MIC_STOPPED_CUE, agentVoiceTailMs, hearsAgentVoice,
  agentVoiceMessage,
} = require('../../hooks/useSpeechRecognition');

const PAGE = path.join(__dirname, '..', '..', 'pages', 'Demopage.js');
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
  send(data) { this.sent.push(data); }
  close() { this.readyState = 3; if (this.onclose) this.onclose({code: 1000, reason: ''}); }
}
FakeSocket.OPEN = 1;

// What the server got, in order: 'audio' for a frame, the control otherwise.
const received = (sock) => sock.sent.map((d) => (typeof d === 'string'
  ? (JSON.parse(d).control || JSON.parse(d).type) : 'audio'));
const framesSent = (sock) => received(sock).filter((d) => d === 'audio').length;
const ends = (sock) => received(sock).filter((d) => d === 'final').length;
// Frames heard over the agent's voice, sent to the hearing recorder only (#361 P0).
const recorded = (sock) => received(sock).filter((d) => d === 'agent_voice').length;

// The page's microphone and audio graph, with the latencies it reports.
function fakeAudio({rate = 16000, outputLatency, baseLatency, inputLatency} = {}) {
  const track = {stop: jest.fn(),
    getSettings: () => (inputLatency === undefined ? {} : {latency: inputLatency})};
  const audio = {tracks: [track], processor: null};
  audio.stream = {getTracks: () => audio.tracks, getAudioTracks: () => audio.tracks};
  audio.AudioContext = class {
    constructor() {
      this.sampleRate = rate;
      this.destination = {};
      this.close = jest.fn();
      if (outputLatency !== undefined) this.outputLatency = outputLatency;
      if (baseLatency !== undefined) this.baseLatency = baseLatency;
    }
    createMediaStreamSource() { return {connect: jest.fn(), disconnect: jest.fn()}; }
    createScriptProcessor(size) {
      audio.processor = {bufferSize: size, connect: jest.fn(), disconnect: jest.fn(), onaudioprocess: null};
      return audio.processor;
    }
  };
  // One captured frame of the size the page asked for.
  audio.frame = () => {
    const samples = new Float32Array(audio.processor.bufferSize);
    audio.processor.onaudioprocess({inputBuffer: {getChannelData: () => samples}});
  };
  return audio;
}

const NAMES = ['fetch', 'navigator', 'window', 'effectiveUserId', 'micTurnText', 'MIC_FRAME_SAMPLES',
  'setInputMessage', 'setLiveHeard', 'handleSendRef', 'openSttLink', 'sttConfigMessage', 'micOf',
  'recognitionRef', 'setIsRecording', 'micBusyRef', 'pushNotification', 'MIC_STOPPED_CUE',
  'ttsActiveRef', 'agentVoiceEndedAtRef', 'agentVoiceTailMs', 'hearsAgentVoice', 'agentVoiceMessage'];

// The playback state the page's render feeds the gate with.
const voiceState = () => ({ttsActiveRef: {current: false}, agentVoiceEndedAtRef: {current: null}});

// The page with its mic open (the one mic: the button and the page start the
// same always-on mic, owner 2026-11-29).
async function chatPage(graph, voice = voiceState()) {
  const audio = fakeAudio(graph);
  const values = {
    fetch: async () => ({ok: true, json: async () => ({url: 'ws://127.0.0.1:8005'})}),
    navigator: {mediaDevices: {getUserMedia: async () => audio.stream}},
    window: {AudioContext: audio.AudioContext},
    effectiveUserId: '42',
    micTurnText,
    MIC_FRAME_SAMPLES,
    setInputMessage: () => {},
    setLiveHeard: () => {},
    handleSendRef: {current: () => {}},
    openSttLink,
    sttConfigMessage,
    micOf,
    recognitionRef: {current: null},
    setIsRecording: () => {},
    micBusyRef: {current: true},
    pushNotification: () => {},
    MIC_STOPPED_CUE,
    ttsActiveRef: voice.ttsActiveRef,
    agentVoiceEndedAtRef: voice.agentVoiceEndedAtRef,
    agentVoiceTailMs,
    hearsAgentVoice,
    agentVoiceMessage,
  };
  const tier = cut(SRC, 'const _useStreamingWhisper = async () => {', 'const _useWebSpeech = () => {');
  // eslint-disable-next-line no-new-func
  const start = new Function(...NAMES, `${tier}\nreturn _useStreamingWhisper;`)(
    ...NAMES.map((n) => values[n]));
  expect(await start()).toBe(true);
  sockets[0].open();
  return {audio, voice, sock: sockets[0]};
}

// The render-body lines that feed the gate, run as a React render would,
// with the page's playback state at that render.
function render(voice, {isSpeaking = false, isPlayingResponse = false} = {}) {
  // Up to the idle face's sound that follows the feed since 2a90aba0: it is
  // React (useRef, useEffect), not the gate.
  const feed = cut(SRC, '// Keep the echo-cancellation gate fed', '\n  // The idle face is silent.');
  // eslint-disable-next-line no-new-func
  new Function('tts', 'isPlayingResponse', 'ttsActiveRef', 'agentVoiceEndedAtRef', feed)(
    {isSpeaking}, isPlayingResponse, voice.ttsActiveRef, voice.agentVoiceEndedAtRef);
}

beforeAll(() => { global.WebSocket = FakeSocket; });

beforeEach(() => {
  sockets = [];
  jest.useFakeTimers();
  jest.setSystemTime(new Date('2026-11-26T04:50:00Z'));
  jest.spyOn(console, 'log').mockImplementation(() => {});
  jest.spyOn(console, 'warn').mockImplementation(() => {});
});

afterEach(() => {
  jest.useRealTimers();
  console.log.mockRestore();
  console.warn.mockRestore();
});

describe('the tail after the agent stops speaking', () => {
  test('is the frame being captured plus the latency the audio graph reports', () => {
    expect(agentVoiceTailMs({frameSamples: 4096, sampleRate: 16000})).toBe(256);
    expect(agentVoiceTailMs({frameSamples: 4096, sampleRate: 16000,
      outputLatencyS: 0.04, inputLatencyS: 0.01})).toBeCloseTo(306, 6);
    expect(agentVoiceTailMs({frameSamples: 4096, sampleRate: 48000})).toBeCloseTo(85.333, 2);
  });

  test('a latency the browser does not report counts as nothing', () => {
    for (const unknown of [undefined, null, NaN, -1, 'x']) {
      expect(agentVoiceTailMs({frameSamples: 4096, sampleRate: 16000,
        outputLatencyS: unknown, inputLatencyS: unknown})).toBe(256);
    }
    expect(agentVoiceTailMs()).toBe(0);
  });

  test('the voice, and the tail after it, are heard as the agent', () => {
    expect(hearsAgentVoice(true, null, 5000, 300)).toBe(true);
    expect(hearsAgentVoice(false, null, 5000, 300)).toBe(false);
    expect(hearsAgentVoice(false, 5000, 5299, 300)).toBe(true);
    expect(hearsAgentVoice(false, 5000, 5300, 300)).toBe(false);
  });
});

describe('the chat page mic', () => {
  test('sends nothing to be decoded while the agent speaks on this page; the recorder gets it', async () => {
    const {audio, voice, sock} = await chatPage();
    render(voice, {isSpeaking: true});
    audio.frame();
    audio.frame();
    expect(framesSent(sock)).toBe(0);
    expect(recorded(sock)).toBe(2);
  });

  test('the frame being captured as the voice stops is not sent (10:20:51, Mm-hmm)', async () => {
    const {audio, voice, sock} = await chatPage();
    render(voice, {isPlayingResponse: true});
    audio.frame();
    render(voice, {isPlayingResponse: false});   // the 112 s reply ended
    jest.advanceTimersByTime(200);                // inside one 256 ms frame
    audio.frame();
    expect(framesSent(sock)).toBe(0);
  });

  test('speech after the tail is sent at once', async () => {
    const {audio, voice, sock} = await chatPage();
    render(voice, {isSpeaking: true});
    render(voice, {isSpeaking: false});
    jest.advanceTimersByTime(256);
    audio.frame();
    expect(framesSent(sock)).toBe(1);
  });

  test('the tail grows by the latencies the graph reports', async () => {
    const {audio, voice, sock} = await chatPage({outputLatency: 0.05, inputLatency: 0.02});
    render(voice, {isPlayingResponse: true});
    render(voice, {isPlayingResponse: false});
    jest.advanceTimersByTime(300);                // 256 + 50 + 20 ms not yet passed
    audio.frame();
    expect(framesSent(sock)).toBe(0);
    jest.advanceTimersByTime(30);
    audio.frame();
    expect(framesSent(sock)).toBe(1);
  });

  test('each stop logs the tail it uses', async () => {
    const {audio, voice} = await chatPage({baseLatency: 0.01});
    render(voice, {isSpeaking: true});
    render(voice, {isSpeaking: false});
    audio.frame();
    audio.frame();
    const said = console.log.mock.calls.map((c) => String(c[0])).filter((l) => l.includes('mic stays deaf'));
    expect(said).toHaveLength(1);
    expect(said[0]).toContain('266 ms');
  });

  test('with no voice at all every frame is sent and nothing is ended', async () => {
    const {audio, sock} = await chatPage();
    audio.frame();
    audio.frame();
    expect(framesSent(sock)).toBe(2);
    expect(ends(sock)).toBe(0);
  });

  test('nothing ends what the server holds when the voice starts (C3)', async () => {
    // Frames, then the voice starts, then it ends, then a frame.  What was
    // heard before the voice and what is heard after the tail reach the
    // server as one stream with no end marker between them, so a word said
    // just before the voice joins the answer given right after it.  Until
    // C3 the page ended the utterance here (MUST A, hartos-17).
    const {audio, voice, sock} = await chatPage();
    audio.frame();
    audio.frame();                                // the person, before the agent speaks
    render(voice, {isPlayingResponse: true});
    audio.frame();
    audio.frame();                                // during the reply: nothing to decode
    render(voice, {isPlayingResponse: false});
    jest.advanceTimersByTime(256);
    audio.frame();                                // after the tail
    // The reply's frames reach the recorder only (#361 P0), never the decoder.
    expect(received(sock)).toEqual(['config', 'audio', 'audio', 'agent_voice', 'agent_voice', 'audio']);
  });

  // rv_2e86 F1's case ("a mic the person clicked keeps its dictation whole
  // when the agent speaks") is gone with the clicked push-to-talk mic: the
  // button now starts this same mic, so the case above covers it (owner
  // 2026-11-29, one mic).

  test('a reconnect during the reply: the voice is not held for the new socket; the person is (#361 P0)', async () => {
    const {audio, voice, sock} = await chatPage();
    render(voice, {isSpeaking: true});
    audio.frame();                                // recorded while open
    sock.serverClose();
    audio.frame();                                // socket down: dropped, never held
    render(voice, {isSpeaking: false});
    jest.advanceTimersByTime(256);
    audio.frame();                                // the person, held while down
    jest.advanceTimersByTime(500);
    sockets[1].open();
    expect(received(sock)).toEqual(['config', 'agent_voice']);
    expect(received(sockets[1])).toEqual(['config', 'audio']);
  });

  test('a mic that sent nothing before the voice ends nothing', async () => {
    const {audio, voice, sock} = await chatPage();
    render(voice, {isSpeaking: true});
    audio.frame();
    render(voice, {isSpeaking: false});
    jest.advanceTimersByTime(256);
    audio.frame();
    expect(received(sock)).toEqual(['config', 'agent_voice', 'audio']);
  });
});

describe('the render-body feed', () => {
  test('notes when the voice stops, once', () => {
    const voice = voiceState();
    render(voice, {isSpeaking: true});
    expect(voice.ttsActiveRef.current).toBe(true);
    expect(voice.agentVoiceEndedAtRef.current).toBe(null);
    render(voice, {isSpeaking: false});
    const stoppedAt = voice.agentVoiceEndedAtRef.current;
    expect(stoppedAt).toBe(Date.now());
    jest.advanceTimersByTime(5000);
    render(voice, {});                            // a later render, still quiet
    expect(voice.agentVoiceEndedAtRef.current).toBe(stoppedAt);
    expect(voice.ttsActiveRef.current).toBe(false);
  });
});
