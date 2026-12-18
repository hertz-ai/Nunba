/**
 * The agent's panel in video mode (owner 11-29, 12-01: the idle video or the voice orb, never a
 * still picture).
 *
 * #193, owner 12-08: "if audio only the desktop still shows idle avatar while audio is playing , it
 * shd switch media mode is what we discussed and designed and coded".  The design he agreed 11-30:
 * "when audio only arrives without video play audio visualiser and sset future mode for this until a
 * video frame arrives and switches the mode to video with idle vide".  Android has it (RN 1709a76c7,
 * d3e196d07: the frame holds the visualizer after the voice, until a reply clip or the lip-synced
 * face); the desktop played a voice-only reply over the idle clip.  The page's own writers do it:
 * playPushedTts's onStart takes the idle clip off the panel (the existing orb branch shows), and
 * startFace puts it back under the face.
 *
 * #185: since #129 (1a871da8) a reply's face plays on its own layer, so its end no longer ran
 * handleMediaEnded, which put the idle clip back; a panel left with no idle clip stayed on the orb.
 * startFace now gives the face the idle clip under it, so its end fades onto it.
 *
 * #176: handleButtonClick blanked the idle clip on every click, and the idle effect, keyed on the
 * agent, never ran again for a click on the agent already open (Recents).  The hevolve.ai twin was
 * fixed the same way in Hevolve 24053ef.  Review F2: agents are compared by agentKey, as one side's
 * id can be a number and the other's a string.
 *
 * Demopage is too large to render in a unit test, so each piece is cut out of Demopage.js and run as
 * written, the way the other Demopage tests do (demopageVoiceOnTheDeviceUsed, twoAgentsOneName).
 */
import fs from 'fs';
import path from 'path';
import {agentKey} from '../../utils/agentMediaMode';
import {idleLinkOf} from '../../utils/idleFace';
import {agentPath} from '../../utils/agentSlug';
import {replyFace, replySeconds, sentencesFrom, faceHidden, faceShown} from '../../utils/liveAvatar';

// CRLF read as LF: a Windows checkout must not hide the markers.
const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b);
}

const bindable = (scope) => Object.keys(scope)
  .filter((n) => n !== 'default' && /^[A-Za-z_$][\w$]*$/.test(n));

function run(code, scope) {
  const names = bindable(scope);
  // eslint-disable-next-line no-new-func
  return new Function(...names, code)(...names.map((n) => scope[n]));
}

const IDLE = '/avatar/idle/1796072370280.mp4';
const AGENT = {prompt_id: 1796072370280, name: 'Einstein', teacher_avatar_id: 1000000028,
  fillers: [{type: 'idle', page_link: IDLE, source: 'local_face'}]};
const IDLE_B = '/avatar/idle/1796072370281.mp4';
const FACE_B = {prompt_id: 1796072370281, name: 'Rumi', teacher_avatar_id: 1000000029,
  fillers: [{type: 'idle', page_link: IDLE_B, source: 'local_face'}]};
const VOICE_C = {prompt_id: 1796072370282, name: 'Voice only'}; // no face, no idle clip

// The media column's branch, cut from its JSX line: in video mode 'video' (the idle clip and the
// face layer) or 'orb' (the `) : mediaMode === 'video' ? (` branch, demopageVideoPanelIsIdleVideoOrVoice).
const BRANCH_START = "                      {mediaMode === 'video' && ";
function shows(s) {
  const cond = cut(BRANCH_START, ' ? (\n').trim().slice(1); // the JSX '{' goes
  // A clip on the panel is taken as playing: its first frame is demopageFaceWaitShowsTheOrb's (#229).
  const video = run(`return Boolean(${cond});`, {mediaMode: s.mediaMode, videoUrl: s.videoUrl,
    liveFace: s.liveFace, clipSeen: s.videoUrl, clipIn: s.videoUrl});
  if (s.mediaMode !== 'video') return video ? 'video' : 'not video';
  return video ? 'video' : 'orb';
}

const PLAYER = `${cut('  const playPushedTts = useCallback((data, {startAt} = {}) => {', '\n  }, []);')}
  }, []);`;
// The page's one rule for a voice with no face (#193, audit 18 Dec): the pushed clip's start and the
// page's own voice both call it.
const TAKES_THE_PANEL = cut('  const voiceTakesThePanel = useCallback(',
  '\n  useEffect(() => {\n    if (tts.isSpeaking) voiceTakesThePanel();');
const FACE = `${cut('  const startFace = useCallback((data, stream) => {', '\n  }, [playPushedTts]);')}
  }, [playPushedTts]);`;
// The face layer's first frame (#229: the idle clip goes back under the face here, not at its start).
const FACE_SEEN = `${cut('  const faceSeen = () => {', '\n  };')}\n  };`;

// The page's panel with the page's own TTS player (playPushedTts) and face starter (startFace), each
// run as written with the real clip player and guards.  The person's mode is never switched: any
// mode setter in reach throws.
function desktopPanel({mediaMode = 'video', videoUrl = IDLE, idle = IDLE, speaker = true} = {}) {
  const p = {mediaMode, videoUrl, liveFace: null};
  const el = {
    loads: [], set src(v) { this.loads.push(v); }, get src() { return ''; },
    play() { return Promise.resolve(); }, pause() {},
  };
  let mods;
  jest.isolateModules(() => {
    mods = {
      guards: require('../../utils/ttsGuards'),
      player: require('../../services/ttsClipPlayer'),
      retry: require('../../utils/chatRetry'),
    };
  });
  const requestIdRef = {current: null};
  p.turn = mods.retry.startTurn(requestIdRef);
  const noModeSwitch = () => { throw new Error("the person's mode was switched"); };
  const scope = {
    stopLiveAvatar: () => false,
    cutEarlierSpeechRef: {current: () => {}},
    takeHeardTurnRef: {current: () => {}},
    agentInFront: () => ({promptId: undefined, visible: true}),
    ...mods.guards,
    ...mods.player,
    getTtsAudioElement: () => el,
    useCallback: (fn) => fn,
    console: {log: () => {}, warn: () => {}, error: () => {}},
    document: {addEventListener: () => {}, removeEventListener: () => {}},
    requestIdRef,
    ttsEnabledRef: {current: speaker},
    audioRef: {current: null},
    setIsPlayingResponse: () => {},
    setVideoUrl: (u) => { p.videoUrl = typeof u === 'function' ? u(p.videoUrl) : u; },
    idleVideoUrlRef: {current: idle},
    typeWithClip: () => {}, // #194: the typing follows the clips (demopageTypingFollowsTheVoice)
    mediaModeRef: {current: mediaMode},
    setMediaMode: noModeSwitch,
    changeMediaMode: noModeSwitch,
  };
  scope.voiceTakesThePanel = run(`${TAKES_THE_PANEL}\nreturn voiceTakesThePanel;`, scope);
  const playPushedTts = run(`${PLAYER}\nreturn playPushedTts;`, scope);
  const startFace = run(`${FACE}\nreturn startFace;`, {
    ...scope,
    playPushedTts,
    replyFace, replySeconds, sentencesFrom, faceHidden,
    replyFacesRef: {current: new Map()},
    liveAvatarRef: {current: null},
    startLiveAvatar: ({streamUrl}) => ({url: `blob:${streamUrl}`, attached: false, active: true,
      grow() {}, stop() { this.active = false; }}),
    faceStarted: () => {},
    faceEnded: () => {},
    setLiveFace: (f) => { p.liveFace = typeof f === 'function' ? f(p.liveFace) : f; },
    setTimeout: () => 0,
  });
  // A reply heard with no face: its clip plays in the shared element.
  p.voice = (url = '/tts/audio/r1.wav') => playPushedTts({action: 'TTS', generated_audio_url: url,
    request_id: p.turn});
  p.voiceEnds = () => el.onended && el.onended();
  // A reply with its face: the face starts on its own layer (#129).
  p.face = (stream = '/face/1') => startFace({request_id: p.turn, video_seconds: 3}, stream);
  // Its first frame plays on the layer (the layer's onPlaying).
  p.firstFrame = run(`${FACE_SEEN}\nreturn faceSeen;`, {
    setLiveFace: (f) => { p.liveFace = typeof f === 'function' ? f(p.liveFace) : f; },
    setVideoUrl: scope.setVideoUrl, mediaModeRef: scope.mediaModeRef,
    idleVideoUrlRef: scope.idleVideoUrlRef, faceShown,
  });
  p.shows = () => shows(p);
  return p;
}

// ── #193 ────────────────────────────────────────────────────────────────────────────────────────

describe('#193 a voice-only reply in video mode shows the voice orb until a video reply', () => {
  it('a reply heard with no face takes the idle clip off the panel: the orb shows', () => {
    const p = desktopPanel();
    expect(p.shows()).toBe('video'); // the idle clip before the turn
    p.voice();
    expect(p.videoUrl).toBeNull();
    expect(p.shows()).toBe('orb');
    expect(p.mediaMode).toBe('video'); // only the panel: the next turn still asks for video
  });

  it('the orb holds after the voice ends, until a reply comes with its face (Android d3e196d07)', () => {
    const p = desktopPanel();
    p.voice();
    p.voiceEnds();
    expect(p.shows()).toBe('orb');
    p.voice('/tts/audio/r2.wav'); // the next voice-only reply
    expect(p.shows()).toBe('orb');
    p.face();
    expect(p.liveFace).toEqual({url: 'blob:/face/1', shown: false});
    // #229: the orb stays while the face buffers (it was a black panel for 2.1-3.6 s on #37).
    expect(p.videoUrl).toBeNull();
    expect(p.shows()).toBe('orb');
    p.firstFrame();
    expect(p.videoUrl).toBe(IDLE); // the idle clip under the face's layer (#129)
    expect(p.shows()).toBe('video');
  });

  it("a reply's own clip on the panel is not taken off by a voice", () => {
    const p = desktopPanel({videoUrl: 'https://cdn.example/reply-7.mp4'});
    p.voice();
    expect(p.videoUrl).toBe('https://cdn.example/reply-7.mp4');
    expect(p.shows()).toBe('video');
  });

  it('a clip that is not played (speaker off) leaves the idle clip', () => {
    const p = desktopPanel({speaker: false});
    p.voice();
    expect(p.videoUrl).toBe(IDLE);
  });

  it('voice mode is not changed by a voice', () => {
    const p = desktopPanel({mediaMode: 'audio', videoUrl: null});
    p.voice();
    expect(p.videoUrl).toBeNull();
    expect(p.shows()).toBe('not video');
  });

  it("another agent, or Video picked again, shows that agent's idle clip", () => {
    // The idle effect's switch (keyed on the open agent) and changeMediaMode('video'), as written.
    let videoUrl = null; // the orb, held
    const setVideoUrl = (u) => { videoUrl = typeof u === 'function' ? u(videoUrl) : u; };
    run(IDLE_EFFECT(), {
      idleAgentKeyRef: {current: agentKey(AGENT)}, openedAgentKey: agentKey(FACE_B),
      openedIdleLink: IDLE_B, mediaMode: 'video', idleVideoUrlRef: {current: IDLE},
      setIdleVideoUrl: () => {}, setVideoUrl,
    });
    expect(videoUrl).toBe(IDLE_B);

    videoUrl = null;
    const MODE = `${cut('  const changeMediaMode = (newMode', '\n  };\n')}\n  };`;
    run(`${MODE}\nreturn changeMediaMode;`, {
      setMediaMode: () => {}, rememberChoice: () => {}, currentAgent: AGENT, agentData: null,
      stopLiveAvatar: () => {}, setLiveFace: () => {}, videoRef: {current: null},
      audioRef: {current: null}, setVideoUrl, setAudioUrl: () => {}, setIsPlayingResponse: () => {},
      videoUrl, idleVideoUrl: IDLE, idleLinkOf, failedIdleUrlsRef: {current: new Set()},
    })('video');
    expect(videoUrl).toBe(IDLE);
  });
});

// ── #185 ────────────────────────────────────────────────────────────────────────────────────────

describe("#185 a face puts the open agent's idle clip back on a panel with none", () => {
  it('a face on an empty panel (a pushed reply with no clip) gets the idle clip under it', () => {
    const p = desktopPanel({videoUrl: ''});
    p.face();
    expect(p.shows()).toBe('orb'); // #229: while the face buffers
    p.firstFrame();
    expect(p.videoUrl).toBe(IDLE);
    // Its end fades the layer out (faceHidden), onto the idle clip, not the orb.
    p.liveFace = faceHidden(p.liveFace, p.liveFace.url);
    expect(p.shows()).toBe('video');
    p.liveFace = null;
    expect(p.shows()).toBe('video');
  });

  it('a face over the idle clip leaves it as it is (#129: never reloaded)', () => {
    const p = desktopPanel();
    p.face();
    expect(p.shows()).toBe('video');
    p.firstFrame();
    expect(p.videoUrl).toBe(IDLE);
  });

  it("a reply's own clip on the panel is not replaced", () => {
    const p = desktopPanel({videoUrl: 'https://cdn.example/reply-7.mp4'});
    p.face();
    p.firstFrame();
    expect(p.videoUrl).toBe('https://cdn.example/reply-7.mp4');
  });

  it('voice mode gets no clip', () => {
    const p = desktopPanel({mediaMode: 'audio', videoUrl: null});
    p.face();
    p.firstFrame();
    expect(p.videoUrl).toBeNull();
  });

  it('an agent with no idle clip, or one whose link failed (cleared, not retried), keeps the orb', () => {
    const p = desktopPanel({videoUrl: null, idle: null});
    p.face();
    p.firstFrame();
    expect(p.videoUrl).toBeFalsy();
  });
});

// ── #176 ────────────────────────────────────────────────────────────────────────────────────────

// handleButtonClick, up to its own closing line (as twoAgentsOneName cuts it).
const SWITCHER = () => `${cut('  const handleButtonClick = (chat) => {', '\n  };\n')}\n  };`;
const IDLE_EFFECT = () => cut('    const switched = idleAgentKeyRef.current !== openedAgentKey;',
  '    // eslint-disable-next-line react-hooks/exhaustive-deps');

// The chat page in video mode with `open` as its agent and its idle clip on the panel.  click(chat)
// runs the page's own handler, then the idle effect when React would run it: when the open agent's
// key or idle link changed (its deps).
function chatPage(open) {
  const p = {open, videoUrl: idleLinkOf(open), idleVideoUrl: idleLinkOf(open), urls: [],
    messageSets: 0, stops: 0};
  const keyRef = {current: agentKey(open)};
  let deps = [agentKey(open), idleLinkOf(open)];
  const setVideoUrl = (v) => { p.videoUrl = typeof v === 'function' ? v(p.videoUrl) : v; };
  p.click = (chat) => {
    const scope = {
      currentAgent: p.open,
      messages: [{type: 'user', content: 'hello'}],
      logger: {log: () => {}},
      stopLiveAvatar: () => { p.stops += 1; },
      setUploadedImage: () => {},
      setVideoUrl,
      setCurrentAgent: (v) => { p.open = v; },
      saveMessagesToStorage: () => {},
      isGlobalSetupCard: () => false,
      setMessages: () => { p.messageSets += 1; },
      setTimeout: () => 0,
      loadMessagesFromStorage: () => [],
      forgetServerHistory: () => {}, // an open reads the server, not the cache (rv_278 C1)
      withOpenChatAsks: (m) => m,
      mergeCarriedSetupCards: (m) => m,
      askStatesRef: {current: {}},
      setIsOpen: () => {},
      navigate: (url) => { p.urls.push(url); },
      agentPath,
      agentKey,
    };
    run(`${SWITCHER()}\nreturn handleButtonClick;`, scope)(chat);
    const next = [agentKey(p.open), idleLinkOf(p.open)];
    if (next.some((d, i) => d !== deps[i])) {
      run(IDLE_EFFECT(), {
        idleAgentKeyRef: keyRef, openedAgentKey: next[0], openedIdleLink: next[1], mediaMode: 'video',
        idleVideoUrlRef: {current: p.idleVideoUrl},
        setIdleVideoUrl: (v) => { p.idleVideoUrl = v; },
        setVideoUrl,
      });
    }
    deps = next;
  };
  return p;
}

describe('#176 a click on the agent already open keeps its idle clip', () => {
  it('a Recents click on the agent already open leaves its idle clip on the panel', () => {
    const p = chatPage(AGENT);
    p.click(AGENT);
    expect(p.videoUrl).toBe(IDLE);
  });

  it('the same agent with its id as a string is still the agent open (review F2)', () => {
    const p = chatPage(AGENT);
    p.click({...AGENT, prompt_id: String(AGENT.prompt_id)});
    expect(p.videoUrl).toBe(IDLE);
    expect(p.urls).toEqual([]); // not a switch: its chat is not cleared and reloaded
    expect(p.messageSets).toBe(0);
  });

  it("a real switch shows the new agent's own idle clip, or the orb for an agent with none", () => {
    const p = chatPage(AGENT);
    p.click(FACE_B);
    expect(p.videoUrl).toBe(IDLE_B);
    expect(p.urls).toEqual([agentPath(FACE_B)]);
    p.click(VOICE_C);
    expect(p.videoUrl).toBeNull();
  });

  it('the All Agents pick of the agent already open, its id a string, changes nothing (F2)', () => {
    const SELECT = `${cut('  const handleAgentSelect = (agent) => {', '\n  };\n')}\n  };`;
    const seen = {messageSets: 0, later: 0, clicks: 0};
    const scope = {
      setShowAgentsOverlay: () => {},
      logger: {log: () => {}},
      currentAgent: AGENT,
      messages: [{type: 'user', content: 'hello'}],
      saveMessagesToStorage: () => {},
      setMessages: () => { seen.messageSets += 1; },
      isGlobalSetupCard: () => false,
      setTimeout: () => { seen.later += 1; return 0; },
      handleButtonClick: () => { seen.clicks += 1; },
      agentKey,
    };
    run(`${SELECT}\nreturn handleAgentSelect;`, scope)({...AGENT, prompt_id: String(AGENT.prompt_id)});
    expect(seen).toEqual({messageSets: 0, later: 0, clicks: 0});
  });
});
