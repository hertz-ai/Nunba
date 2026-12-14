/**
 * #361 on the real page in Chrome: the chat mic stays on while the agent talks.
 *
 * Owner 12-08: "why will mic mute unmute?" and "is it not saying always on and have AEC from
 * mic line?".  The page opens its mic with echoCancellation 'all' (Demopage MIC_CONSTRAINTS),
 * so the browser takes everything the device plays off the line, and every frame the mic
 * captures goes to the speech socket, the agent's voice or not.  Until then the mic went deaf
 * while the agent spoke: each frame went out as {"control":"agent_voice"} instead.
 *
 * The page runs unchanged; only the edges are faked:
 *   - the network (cy.intercept): the agent list, "speech is ready" (the page then opens its
 *     mic by itself, as it does live), the speech socket's address, and one short clip of the
 *     agent's voice (the AAC track of the #129 fixture);
 *   - the speech socket (a WebSocket stand-in for that one URL, recording what the page sends);
 *   - the microphone: getUserMedia answers with a real MediaStream from a Web Audio
 *     oscillator, so the page's own AudioContext and ScriptProcessor capture real frames.
 * The agent's voice comes in through realtimeService's own frame handler
 * (_dispatchSocialPayload, what an SSE frame calls), shaped as HARTOS pushes an agent's own
 * reply, and plays in the page's TTS <audio> element (playPushedTts sets isPlayingResponse).
 *
 * Run it only with the live app out of reach (dev server with the API base on a dead port,
 * blockHosts for :5000, :3000 and :8088), as tonight's run is set up.
 */
const AGENT = {
  prompt_id: 990361,
  id: 990361,
  name: 'Cypress Mic 361',
  type: 'local',
  is_active: true,
  is_public: false,
  create_agent: false,
  user_id: 0,
  image_url: '',
  created_date: '2025-01-01T00:00:00',
};
const STT_PATH = '/cy-stt-361';
const VOICE_URL = '/cy-fixture/voice-361.mp4';
// design_r2 R3: both tiers ask for this mic.
const SPEECH_MIC = {echoCancellation: 'all', noiseSuppression: true, autoGainControl: true, sampleRate: 16000};

const seed = (win) => {
  win.localStorage.setItem('hart_sealed', 'true');
  win.localStorage.setItem('hart_language', 'en');
  win.localStorage.setItem('hart_name', 'CypressProbe');
  win.localStorage.setItem('welcome_done', 'true');
  win.localStorage.setItem('guest_mode', 'true');
  win.localStorage.setItem('guest_user_id', 'cypress-361-probe');
  // No face: the reply is heard, in the page's TTS <audio> element.
  win.localStorage.setItem('nunba_media_mode', 'audio');
  // Speech on, so the agent's push is played (utils/ttsGuards.initialTtsEnabled).
  win.localStorage.setItem('nunba_speech_consent', 'granted');
  win.localStorage.setItem('tts_enabled', 'true');
  // The page opens this agent (Demopage's saved-agent restore).
  win.localStorage.setItem('active_agent_id', String(AGENT.prompt_id));
};

/**
 * The microphone and the speech socket, recorded on win.__cy361:
 *   asks:   each getUserMedia call's constraints;
 *   tracks: each mic track handed out, with how often the page stopped it;
 *   sent:   what the page sent on the speech socket, in order ({t, kind}); kind is 'audio' for
 *           a binary frame, else the message's control or type ('config', 'agent_voice', ...);
 *   voice:  when the agent's voice started and ended in the page's <audio> element.
 */
const fakeMicAndSocket = (win) => {
  const rec = {asks: [], tracks: [], sent: [], voice: {playingAt: null, endedAt: null}};
  win.__cy361 = rec;
  const now = () => win.performance.now();

  win.navigator.mediaDevices.getUserMedia = (constraints) => {
    rec.asks.push(JSON.parse(JSON.stringify(constraints)));
    // A real stream with a live audio track: a quiet tone at the rate the page asks for.
    const ctx = new win.AudioContext({sampleRate: 16000});
    const tone = ctx.createOscillator();
    const level = ctx.createGain();
    level.gain.value = 0.05;
    const out = ctx.createMediaStreamDestination();
    tone.connect(level).connect(out);
    tone.start();
    const track = out.stream.getAudioTracks()[0];
    const entry = {track, stops: 0};
    const stop = track.stop.bind(track);
    track.stop = () => { entry.stops += 1; stop(); };
    rec.tracks.push(entry);
    return Promise.resolve(out.stream);
  };

  const RealSocket = win.WebSocket;
  function SpeechSocket(url, protocols) {
    if (!String(url).includes(STT_PATH)) {
      return protocols === undefined ? new RealSocket(url) : new RealSocket(url, protocols);
    }
    this.url = url;
    this.readyState = 0;
    this.send = (data) => {
      let kind = 'audio';
      if (typeof data === 'string') {
        const msg = JSON.parse(data);
        kind = msg.control || msg.type || 'text';
      }
      rec.sent.push({t: now(), kind});
    };
    this.close = () => {
      this.readyState = 3;
      if (this.onclose) this.onclose({code: 1000, reason: ''});
    };
    win.setTimeout(() => {
      this.readyState = 1;
      if (this.onopen) this.onopen({});
    }, 0);
  }
  SpeechSocket.CONNECTING = 0;
  SpeechSocket.OPEN = 1;
  SpeechSocket.CLOSING = 2;
  SpeechSocket.CLOSED = 3;
  win.WebSocket = SpeechSocket;

  // The agent's voice: the page's TTS <audio> element (services/ttsAudioElement).  Media
  // events do not bubble; capture on the document still sees them.
  win.document.addEventListener('playing', (e) => {
    if (e.target.tagName === 'AUDIO' && rec.voice.playingAt === null) rec.voice.playingAt = now();
  }, true);
  win.document.addEventListener('ended', (e) => {
    if (e.target.tagName === 'AUDIO' && rec.voice.playingAt !== null && rec.voice.endedAt === null) {
      rec.voice.endedAt = now();
    }
  }, true);
};

const stubPage = () => {
  cy.intercept('GET', '**/prompts*', {statusCode: 200, body: {prompts: [AGENT], success: true, is_online: true}})
    .as('prompts');
  cy.intercept('GET', '**/getprompt_all/**', {statusCode: 200, body: []});
  cy.intercept('GET', '**/getprompt/**', {statusCode: 200, body: []});
  cy.intercept('GET', '**/api/llm/status', {
    statusCode: 200, body: {available: true, model_name: 'qwen-2.5', setup_needed: false}});
  cy.intercept('GET', '**/backend/health', {statusCode: 200, body: {status: 'healthy'}});
  cy.intercept('GET', '**/agents/sync*', {statusCode: 200, body: {agents: []}});
  // Speech is ready: the page opens its mic by itself (Demopage's start-up poll, 4 s in).
  cy.intercept('GET', '**/api/ai/bootstrap/status', {
    statusCode: 200, body: {steps: {stt: {status: 'ready'}}, phase: 'running'}}).as('bootstrap');
  // Where the speech socket is (Demopage _useStreamingWhisper).
  cy.intercept('GET', '**/voice/stt/stream-port', {
    statusCode: 200, body: {url: `ws://127.0.0.1:5999${STT_PATH}`}}).as('sttPort');
  // About 2 s of the agent's voice: the AAC track of the #129 fixture.
  cy.intercept('GET', `**${VOICE_URL}`, {
    fixture: 'face-reply-129.mp4,null', headers: {'content-type': 'audio/mp4', 'cache-control': 'no-store'}})
    .as('voice');
  // No real pushes reach this page.
  cy.intercept('GET', '**/events/stream*', {statusCode: 204, body: ''});
  cy.intercept('GET', '**/api/wamp/ticket*', {statusCode: 404, body: ''});
  cy.intercept('POST', '**/api/storage/set', {statusCode: 200, body: {success: true}});
};

const openPageWithMic = () => {
  stubPage();
  cy.visit('/local', {
    timeout: 60000,
    failOnStatusCode: false,
    onBeforeLoad: (win) => { seed(win); fakeMicAndSocket(win); },
  });
  cy.wait('@prompts', {timeout: 60000});
  cy.wait('@sttPort', {timeout: 30000});
  // The mic is open and its frames reach the socket before the agent says anything.
  cy.window({timeout: 20000}).should((win) => {
    const {asks, sent} = win.__cy361;
    expect(asks.length, 'getUserMedia calls').to.be.greaterThan(0);
    expect(sent.filter((s) => s.kind === 'audio').length,
      'audio frames on the speech socket before the voice (is the AudioContext running?)').to.be.greaterThan(1);
  });
};

describe('Demopage - the chat mic stays on while the agent talks (#361)', () => {
  beforeEach(() => {
    cy.viewport(1280, 800);
  });

  it('#361 the page asks for the mic once, cancelling everything the device plays (echoCancellation "all")', () => {
    openPageWithMic();
    cy.window().then((win) => {
      const {asks, tracks} = win.__cy361;
      expect(asks, 'getUserMedia calls').to.have.length(1);
      expect(asks[0], 'what the mic was asked for').to.deep.equal({audio: SPEECH_MIC});
      expect(tracks[0].track.readyState, 'the mic track').to.equal('live');
    });
  });

  it("#361 while the agent's voice plays the mic stays on: frames reach the speech socket, no agent_voice, the same track before, during and after", () => {
    openPageWithMic();
    cy.window({timeout: 30000}).should((win) => {
      const l = win.__realtimeService && win.__realtimeService._listeners.get('tts');
      expect(l ? (l.size || l.length || 0) : 0, "the page's 'tts' listeners").to.be.greaterThan(0);
    });
    cy.window().then((win) => {
      // The agent's own push to the agent in front (#20-D): no turn of the person's.
      win.__realtimeService._dispatchSocialPayload({
        action: 'TTS',
        request_id: '',
        prompt_id: AGENT.prompt_id,
        text: 'A short reply from the Cypress fixture.',
        generated_audio_url: VOICE_URL,
      });
    });
    cy.wait('@voice', {timeout: 20000});
    cy.window({timeout: 30000}).should((win) => {
      const {voice, tracks} = win.__cy361;
      expect(voice.playingAt, "the agent's voice started").to.be.a('number');
      // Sampled while it plays: the mic track is live and not muted.
      if (voice.endedAt === null) {
        expect(tracks[0].track.readyState, 'mic track while the voice plays').to.equal('live');
        expect(tracks[0].track.enabled, 'mic track enabled while the voice plays').to.equal(true);
      }
      expect(voice.endedAt, "the agent's voice ended").to.be.a('number');
    });
    // Two frames' time after the voice, so frames past it are in.
    cy.wait(800);
    cy.window().then((win) => {
      const {asks, tracks, sent, voice} = win.__cy361;
      // While the voice played (from 300 ms after it started, when the page has marked it
      // playing, to its end), frames went to be decoded as audio, as at any other time.
      const during = sent.filter((s) => s.t > voice.playingAt + 300 && s.t < voice.endedAt);
      expect(voice.endedAt - voice.playingAt, 'ms the voice played').to.be.greaterThan(1000);
      expect(during.filter((s) => s.kind === 'audio').length, 'audio frames while the voice played')
        .to.be.greaterThan(1);
      // No frame went to the recorder-only path, at any time.
      expect(sent.filter((s) => s.kind === 'agent_voice'), 'agent_voice messages').to.have.length(0);
      // The frame as the voice stopped and those after it are sent as well (no deaf tail).
      expect(sent.filter((s) => s.t >= voice.endedAt && s.kind === 'audio').length,
        'audio frames after the voice').to.be.greaterThan(1);
      // One mic, never stopped or muted: no second getUserMedia, the same live track after.
      expect(asks, 'getUserMedia calls').to.have.length(1);
      expect(tracks, 'mic tracks handed out').to.have.length(1);
      expect(tracks[0].stops, 'times the page stopped the mic track').to.equal(0);
      expect(tracks[0].track.readyState, 'the mic track after the voice').to.equal('live');
      expect(tracks[0].track.enabled, 'the mic track is not muted').to.equal(true);
    });
  });
});
