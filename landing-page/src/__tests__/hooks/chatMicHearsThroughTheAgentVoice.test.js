/**
 * The chat page's mic stays on while the agent talks (#361).
 *
 * Owner 12-08: "why will mic mute unmute?" and "is it not saying always on and
 * have AEC from mic line?"  Until 12-09 the page's mic went deaf while the
 * agent's voice played and for a tail after it (#289), so a person who talked
 * over the agent was not heard.  Now the browser's echo canceller takes the
 * agent's voice off the line (Demopage MIC_CONSTRAINTS, echoCancellation
 * 'all'), and every frame the mic captures goes to the speech server to be
 * decoded, the agent's voice or not.
 *
 * The page's real _useStreamingWhisper is cut out of Demopage.js and RUN, with
 * the real speech link, fake sockets, a fake microphone and fake timers.  The
 * agent's voice is in its scope under the page's own names (tts.isSpeaking,
 * isPlayingResponse, agentVoiceOn), all saying it plays: a tier that read any
 * of them to hold frames back would fail here.
 */
const {
  openSttLink, sttConfigMessage, micOf, micTurnText, MIC_STOPPED_CUE,
} = require('../../hooks/useSpeechRecognition');

const fs = require('fs');
const path = require('path');

const PAGE = path.join(__dirname, '..', '..', 'pages', 'Demopage.js');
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
  send(data) { this.sent.push(data); }
  close() { this.readyState = 3; if (this.onclose) this.onclose({code: 1000, reason: ''}); }
}
FakeSocket.OPEN = 1;

// What the server got, in order: 'audio' for a frame, the control otherwise.
const received = (sock) => sock.sent.map((d) => (typeof d === 'string'
  ? (JSON.parse(d).control || JSON.parse(d).type) : 'audio'));

// The page's microphone and audio graph.
function fakeAudio() {
  const track = {stop: jest.fn(), getSettings: () => ({})};
  const audio = {tracks: [track], processor: null};
  audio.stream = {getTracks: () => audio.tracks, getAudioTracks: () => audio.tracks};
  audio.AudioContext = class {
    constructor() { this.sampleRate = 16000; this.destination = {}; this.close = jest.fn(); }
    createMediaStreamSource() { return {connect: jest.fn(), disconnect: jest.fn()}; }
    createScriptProcessor(size) {
      audio.processor = {bufferSize: size, connect: jest.fn(), disconnect: jest.fn(), onaudioprocess: null};
      return audio.processor;
    }
  };
  // One captured frame of the size the page asked for, every sample at `level`.
  audio.frame = (level = 0) => {
    const samples = new Float32Array(audio.processor.bufferSize).fill(level);
    audio.processor.onaudioprocess({inputBuffer: {getChannelData: () => samples}});
  };
  return audio;
}

// The page with its mic open, and the agent's voice playing or not.
async function chatPage({agentSpeaking}) {
  const audio = fakeAudio();
  const values = {
    tts: {isSpeaking: agentSpeaking},
    isPlayingResponse: agentSpeaking,
    agentVoiceOn: agentSpeaking,
    fetch: async () => ({ok: true, json: async () => ({url: 'ws://127.0.0.1:8005'})}),
    navigator: {mediaDevices: {getUserMedia: async () => audio.stream}},
    window: {AudioContext: audio.AudioContext},
    effectiveUserId: '42',
    micTurnText,
    MIC_FRAME_SAMPLES,
    MIC_CONSTRAINTS,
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
  };
  const names = Object.keys(values);
  const tier = cut(SRC, 'const _useStreamingWhisper = async () => {', 'const _useWebSpeech = () => {');
  // eslint-disable-next-line no-new-func
  const start = new Function(...names, `${tier}\nreturn _useStreamingWhisper;`)(
    ...names.map((n) => values[n]));
  expect(await start()).toBe(true);
  sockets[0].open();
  return {audio, sock: sockets[0]};
}

beforeAll(() => { global.WebSocket = FakeSocket; });

beforeEach(() => {
  sockets = [];
  jest.useFakeTimers();
  jest.spyOn(console, 'log').mockImplementation(() => {});
  jest.spyOn(console, 'warn').mockImplementation(() => {});
});

afterEach(() => {
  jest.useRealTimers();
  console.log.mockRestore();
  console.warn.mockRestore();
});

describe('the chat page mic while the agent talks (#361)', () => {
  test('R1: a frame captured while the agent speaks is sent to be decoded, as PCM', async () => {
    // Nothing else goes out either: no agent_voice message, and no end marker,
    // so the server's own pause decides where an utterance ends (C3).
    const {audio, sock} = await chatPage({agentSpeaking: true});
    audio.frame(0.5);
    audio.frame(0.5);
    expect(received(sock)).toEqual(['config', 'audio', 'audio']);
    for (const frame of sock.sent.slice(1)) {
      expect(frame.byteLength).toBe(MIC_FRAME_SAMPLES * 2);
      expect(new Int16Array(frame)[0]).toBe(16384);
    }
  });

  test('with the agent quiet the same frames go out the same way', async () => {
    const {audio, sock} = await chatPage({agentSpeaking: false});
    audio.frame(0.5);
    audio.frame(0.5);
    expect(received(sock)).toEqual(['config', 'audio', 'audio']);
  });
});
