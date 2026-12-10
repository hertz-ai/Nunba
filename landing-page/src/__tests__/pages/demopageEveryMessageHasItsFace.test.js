/**
 * On a video turn every spoken message shows the agent's face, one after
 * another, in the order they were sent.
 *
 * rv_voice round 3, R3-1 (HIGH): HARTOS spoke an agent's mid-turn sends as
 * audio only, and the page dropped the reply's face whenever the turn's audio
 * was still playing, so a video turn with a send never showed the talking face
 * (probe: reply during the send = NO_FACE).  A held turn whose question was its
 * newest send had no face anywhere.  Now each send carries its own face (HARTOS
 * _speak_send) and the page plays a turn's faces and clips through one queue
 * (services/ttsClipPlayer.queueForTurn), so no face is dropped and none cuts
 * another (rv_voice F7).  R3-3: this is the test of the page's face decision.
 *
 * Demopage's provider tree is not mountable here, so startFace, playReply and
 * the effect that attaches a live face to the <video> are cut out of
 * Demopage.js and run as written, with the real player, the real device guard
 * and the real turn record.  Faked: the live stream (utils/liveAvatar) and the
 * audio element.
 */
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8');

function cut(startText, endText) {
  const a = SRC.indexOf(startText);
  if (a < 0) throw new Error(`not found in Demopage.js: ${startText}`);
  const b = SRC.indexOf(endText, a);
  if (b < 0) throw new Error(`end not found in Demopage.js: ${endText}`);
  return SRC.slice(a, b + endText.length);
}

const FACE_AND_REPLY = cut('  const startFace = useCallback((data, stream) => {',
  '  }, [playPushedTts, startFace]);');
const ATTACH = cut('  useEffect(() => {\n    const live = liveAvatarRef.current;',
  '  }, [liveFaceUrl]);');

const player = require('../../services/ttsClipPlayer');
const guards = require('../../utils/ttsGuards');
const {replyFace, addSentence, replySeconds, sentencesFrom,
  faceShown, faceHidden, faceFaded} = require('../../utils/liveAvatar');
const {rememberOwnTurn} = require('../../utils/chatRetry');

const TURN = 'desk-face-turn';

function audioElement() {
  return {
    src: '', paused: true, ended: false, onended: null, onerror: null, played: [],
    play() { this.paused = false; this.ended = false; this.played.push(this.src); return Promise.resolve(); },
    pause() { this.paused = true; },
    finish() { this.paused = true; this.ended = true; if (this.onended) this.onended(); },
  };
}

function page() {
  const el = audioElement();
  const faces = [];      // every live face the page started, in order
  const heard = [];      // every message the page played as audio
  const clips = [];      // [audio url, startAt] of every clip the page played
  const refs = {
    mediaModeRef: {current: 'video'},
    requestIdRef: {current: TURN},
    // Demopage's open-mic refs (07ebe6b9): each .current is a function.
    cutEarlierSpeechRef: {current: () => {}}, takeHeardTurnRef: {current: () => {}},
    // What the page shows (#20-D): no agent's chat named, page visible.
    agentInFront: () => ({promptId: undefined, visible: true}),
    ttsEnabledRef: {current: true},
    replyFacesRef: {current: new Map()},
    liveAvatarRef: {current: null},
    idleVideoUrlRef: {current: '/idle.mp4'},
    videoRef: {current: null}, // the idle <video> (#129 face end); its seek is demopageFaceEndsOnTheIdleFirstFrame's
  };
  // The idle element plays the idle clip; a reply's face plays on its own layer over it (#129).
  let videoUrl = '/idle.mp4';
  const videoUrlSets = []; // every link the page put on the idle element
  let liveFace = null;     // the reply-face layer: {url, shown} | null
  const liveEl = {};       // the layer's own <video>
  const scope = {
    useCallback: (fn) => fn,
    useEffect: (fn) => fn(),
    startLiveAvatar: ({streamUrl}) => {
      const live = {
        url: `blob:${streamUrl}`, stream: streamUrl, attached: false, active: true, cbs: null,
        grows: [],
        grow(seconds) { this.grows.push(seconds); },
        attach(v, cbs) { this.attached = true; this.cbs = cbs; this.el = v; },
        stop() { this.active = false; if (this.cbs && this.cbs.onStop) this.cbs.onStop(); },
      };
      faces.push(live);
      return live;
    },
    playPushedTts: (data, opts) => {
      heard.push(data.request_id);
      clips.push([data.generated_audio_url, opts && opts.startAt]);
      player.playTtsClip(el, data.generated_audio_url, {requestId: data.request_id});
    },
    shouldPlayPushedClip: guards.shouldPlayPushedClip,
    replyFace, addSentence, replySeconds, sentencesFrom, faceShown, faceHidden, faceFaded,
    getTtsAudioElement: () => el,
    queueForTurn: player.queueForTurn,
    faceCameFor: player.faceCameFor,
    faceStarted: player.faceStarted,
    faceEnded: player.faceEnded,
    setIsPlayingResponse: () => {},
    // As React's setter: an updater reads the link on the panel, and a set to the same link changes
    // nothing on the element, so only a new link is recorded (startFace keeps the idle clip, #185).
    setVideoUrl: (u) => {
      const next = typeof u === 'function' ? u(videoUrl) : u;
      if (next !== videoUrl) videoUrlSets.push(next);
      videoUrl = next;
    },
    setLiveFace: (u) => { liveFace = typeof u === 'function' ? u(liveFace) : u; },
    setAnimatingMessageIndex: () => {},
    typeWithClip: () => {}, // #194: a stopped face's line types on (demopageTypingFollowsTheVoice)
    setTimeout: () => 0,
    console: {log: () => {}},
    ...refs,
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  const build = new Function(...names, `${FACE_AND_REPLY}\nreturn {startFace, playReply};`);
  const {playReply} = build(...names.map((n) => scope[n]));
  // eslint-disable-next-line no-new-func
  const attachFn = new Function(...names, 'liveFaceUrl', 'liveVideoRef', ATTACH);
  const attach = () => attachFn(...names.map((n) => scope[n]), liveFace ? liveFace.url : null,
    {current: liveEl});
  return {
    el, faces, heard, clips, refs, liveEl, videoUrlSets,
    idleLink: () => videoUrl,
    layer: () => liveFace,
    // The layer's own <video> events (Demopage's onPlaying / onTransitionEnd on it).
    layerPlays() { liveFace = faceShown(liveFace); },
    layerFaded() { liveFace = faceFaded(liveFace); },
    receive(id, stream, audio = `/tts/audio/${id}.wav`) {
      playReply({request_id: id, generated_video_url: stream, generated_audio_url: audio});
      attach(); // React runs the effect when videoUrl changes
    },
    // One sentence of a reply spoken sentence by sentence (HARTOS a36deb8d4): the reply's one
    // face stream, its own clip, and the reply's length so far (#121).
    sentence(i, seconds, final = false, id = TURN) {
      playReply({request_id: id, generated_video_url: '/face/reply', video_seconds: seconds,
        generated_audio_url: `/tts/audio/s${i}.wav`, sentence_index: i, sentence_final: final,
        msg_id: `${id}:${i}${final ? ':final' : ''}`});
      attach();
    },
    faceEnds(i) { faces[i].cbs.onEnd({natural: true}); attach(); },
    faceStoppedByPerson(i) { faces[i].stop(); attach(); },
  };
}

beforeEach(() => {
  try { window.localStorage.clear(); } catch (_) { /* no storage */ }
  player._resetTtsClipPlayer();
  rememberOwnTurn(TURN);
});

test('a send shows its face; the next send\'s face waits for it, then shows', () => {
  const p = page();
  p.receive(`${TURN}-intermediate-1`, '/face/1');
  p.receive(`${TURN}-intermediate-2`, '/face/2');
  expect(p.faces.map((f) => f.stream)).toEqual(['/face/1']);
  p.faceEnds(0);
  expect(p.faces.map((f) => f.stream)).toEqual(['/face/1', '/face/2']);
  expect(p.heard).toEqual([]);
});

test("the reply's face after a send still being said as audio waits, then shows (was NO_FACE)", () => {
  const p = page();
  player.playTtsClip(p.el, '/tts/audio/q1.wav', {requestId: `${TURN}-intermediate-1`});
  p.receive(TURN, '/face/reply');
  expect(p.faces).toEqual([]);
  p.el.finish();
  expect(p.faces.map((f) => f.stream)).toEqual(['/face/reply']);
});

test("a send's audio that comes while the turn's face is showing waits; the face is not cut", () => {
  const p = page();
  p.receive(`${TURN}-intermediate-1`, '/face/1');
  expect(player.playTtsClip(p.el, '/tts/audio/q2.wav', {requestId: `${TURN}-intermediate-2`})).toBe('queued');
  expect(p.faces[0].active).toBe(true);
  p.faceEnds(0);
  expect(p.el.played).toEqual(['/tts/audio/q2.wav']);
});

test('a held turn whose question was its newest send shows that question\'s face', () => {
  // The reply equal to the newest send makes no clip; the send's own face is the face.
  const p = page();
  p.receive(`${TURN}-intermediate-1`, '/face/question');
  expect(p.faces.map((f) => f.stream)).toEqual(['/face/question']);
});

test('the same face delivered twice (SSE and WAMP) shows once', () => {
  const p = page();
  p.receive(`${TURN}-intermediate-1`, '/face/1');
  p.receive(`${TURN}-intermediate-1`, '/face/1');
  p.faceEnds(0);
  expect(p.faces).toHaveLength(1);
});

test('when the person cuts in, the rest of the turn\'s faces do not start', () => {
  const p = page();
  p.receive(`${TURN}-intermediate-1`, '/face/1');
  p.receive(`${TURN}-intermediate-2`, '/face/2');
  p.faceStoppedByPerson(0);
  expect(p.faces).toHaveLength(1);
});

test('a face of a message the page already said itself is not shown', () => {
  const p = page();
  expect(player.claimForPage(`${TURN}-intermediate-1`)).toBe(true);
  p.receive(`${TURN}-intermediate-1`, '/face/1');
  expect(p.faces).toEqual([]);
});

test('off video mode a message with a face is heard, as before', () => {
  const p = page();
  p.refs.mediaModeRef.current = 'audio';
  p.receive(`${TURN}-intermediate-1`, '/face/1');
  expect(p.faces).toEqual([]);
  expect(p.heard).toEqual([`${TURN}-intermediate-1`]);
});

// ── one face per spoken reply (#121 face half) ─────────────────────────────────
// A reply spoken sentence by sentence (HARTOS a36deb8d4) brings each sentence in its own bundle,
// all with the reply's ONE stream (HARTOS avatarforcing_tool.add_live_avatar), its own clip and
// the reply's length so far.  The owner, 12-04: "I got three video with three abrupt transitions".

test('a reply spoken sentence by sentence shows one face, which grows; no clip of it is played', () => {
  const p = page();
  p.sentence(0, 2);
  p.sentence(1, 5);
  p.sentence(2, 6, true);
  expect(p.faces.map((f) => f.stream)).toEqual(['/face/reply']);
  expect(p.faces[0].grows).toEqual([2, 5, 6]);
  expect(p.clips).toEqual([]);
});

test('the same sentence brought twice (SSE and WAMP) grows the face once', () => {
  const p = page();
  p.sentence(0, 2);
  p.sentence(1, 5);
  p.sentence(1, 5);
  expect(p.faces).toHaveLength(1);
  expect(p.faces[0].grows).toEqual([2, 5]);
});

test('when the one face fails, every sentence is heard, in order (review C2)', () => {
  const p = page();
  p.sentence(0, 2);
  p.sentence(1, 5);
  p.faces[0].cbs.onFail();
  p.sentence(2, 6, true); // came after the face failed: heard in its place
  expect(p.clips).toEqual([
    ['/tts/audio/s0.wav', undefined], ['/tts/audio/s1.wav', undefined],
    ['/tts/audio/s2.wav', undefined]]);
});

test('a face cut mid-reply says the rest from where it stopped, then every later sentence', () => {
  const p = page();
  p.sentence(0, 2);
  p.sentence(1, 5);
  p.sentence(2, 6, true);
  p.faces[0].cbs.onEnd({natural: false, playedS: 3, cut: true}); // stopped 1 s into sentence 1
  expect(p.clips).toEqual([['/tts/audio/s1.wav', 1], ['/tts/audio/s2.wav', undefined]]);
});

test('sentences that came while the face waited its turn are in it when it starts', () => {
  const p = page();
  p.receive(`${TURN}-intermediate-1`, '/face/1');
  p.sentence(0, 2);
  p.sentence(1, 5);
  expect(p.faces.map((f) => f.stream)).toEqual(['/face/1']);
  p.faceEnds(0);
  expect(p.faces.map((f) => f.stream)).toEqual(['/face/1', '/face/reply']);
  expect(p.faces[1].grows).toEqual([5]);
});

// #129 (owner 12-03): "the video end start are abrupt while switching from idle to playback and
// vice versa ... no gap between playbACKS".  A reply's face plays on its own layer over the idle clip;
// the idle element is never handed to a face, so it never goes blank waiting for the face's first
// frames and never reloads from frame 0 when the face ends.
describe("a reply's face plays on its own layer over the idle clip (#129)", () => {
  test('the face takes its own layer, and the idle link is never replaced', () => {
    const p = page();
    p.receive(`${TURN}-intermediate-1`, '/face/1');
    expect(p.faces).toHaveLength(1);
    expect(p.faces[0].attached).toBe(true);
    expect(p.faces[0].el).toBe(p.liveEl);
    expect(p.layer()).toEqual({url: p.faces[0].url, shown: false}); // see-through while it buffers
    expect(p.videoUrlSets).toEqual([]);
    expect(p.idleLink()).toBe('/idle.mp4');
  });

  test('it fades in at its first frame, out at its end, and the idle clip never stopped', () => {
    const p = page();
    p.receive(`${TURN}-intermediate-1`, '/face/1');
    p.layerPlays();
    expect(p.layer().shown).toBe(true);
    p.faceEnds(0);
    expect(p.layer()).toEqual({url: p.faces[0].url, shown: false, hiding: true}); // fading out
    p.layerFaded();
    expect(p.layer()).toBe(null);
    expect(p.videoUrlSets).toEqual([]);
  });

  test('stopped by the person: the face fades out over the idle clip, no reload', () => {
    const p = page();
    p.receive(`${TURN}-intermediate-1`, '/face/1');
    p.layerPlays();
    p.faceStoppedByPerson(0);
    expect(p.layer().shown).toBe(false);
    expect(p.videoUrlSets).toEqual([]);
  });

  test('a face that fails before its first frame leaves at once and the message is heard', () => {
    const p = page();
    p.receive(`${TURN}-intermediate-1`, '/face/1');
    p.faces[0].cbs.onFail();
    expect(p.layer()).toBe(null);
    expect(p.heard).toContain(`${TURN}-intermediate-1`);
    expect(p.videoUrlSets).toEqual([]);
  });
});

// #129 code review M1: a mode change mid-reply stops the face, and the new mode may not render
// the layer, so its fade-out would never end; the layer goes at once with the stop.
test('a mode change mid-reply removes the face layer at once', () => {
  const MODE = cut('  const changeMediaMode = (newMode', "    if (newMode === 'text') {");
  const stopAt = MODE.indexOf('stopLiveAvatar();');
  const clearAt = MODE.indexOf('setLiveFace(null);');
  expect(stopAt).toBeGreaterThan(0);
  expect(clearAt).toBeGreaterThan(stopAt);
});
