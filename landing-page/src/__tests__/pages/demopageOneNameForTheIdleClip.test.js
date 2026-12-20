/**
 * #324 items 5 + 6 (owner 19 Dec: "fold all of them, no parallel variables, but understand the
 * nuances").  The page keeps the open agent's idle clip (idleVideoUrl) and the panel's mode
 * (mediaMode) as state, and copies of them (idleVideoUrlRef, mediaModeRef) that an effect writes
 * after each commit.  The copies are for code made once and run later: the WAMP/SSE handlers'
 * playReply, the voice's start (voiceTakesThePanel) and a face's end, which would otherwise see the
 * values from when they were made (as ttsEnabledRef is for playPushedTts).  Code the page renders
 * anew each time read the copies too, and handleMediaEnded read both names in one handler; until the
 * copy's effect runs, the copy is the last value, so the two names disagreed.  The opening effect is
 * declared before the copy's effect, so in the commit that changes the clip it always saw the last
 * one: a clip changed twice in a row (a new listing's clip right after the first) left the older
 * clip on the panel.  Each case below is that window: the state is new, the copy not yet.
 * Demopage is too large to render in a unit test, so each block is cut out of Demopage.js and run
 * as written, the way the other Demopage tests do.
 */
import fs from 'fs';
import path from 'path';
import {afterVideoError, idleLinkOf, sameMediaUrl} from '../../utils/idleFace';
import {faceShown} from '../../utils/liveAvatar';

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

function run(code, scope, ret) {
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  return new Function(...names, `${code}\n${ret ? `return ${ret};` : ''}`)(...names.map((n) => scope[n]));
}

const IDLE_EFFECT = cut('    const switched = idleAgentKeyRef.current !== openedAgentKey;',
  '    // eslint-disable-next-line react-hooks/exhaustive-deps');
const FACE_SEEN = `${cut('  const faceSeen = () => {', '\n  };')}\n  };`;
const ENDED = cut('  const handleMediaEnded = (', '\n  const handleButtonClick');
const LOADED = cut('  const handleLoadedMetadata = (', '\n  const handleLoadedMetadataaudio');
const ERROR_HANDLER = cut('  const handleVideoError = (e) => {', '\n  const handleMediaEnded');

const OLDER = '/avatar/idle/older.mp4'; // the copy, one commit behind
const IDLE = '/avatar/idle/7.mp4'; // the state: the clip the page has now
const abs = (u) => new URL(u, window.location.href).href; // an element's src, as the browser makes it

describe('#324: the page reads the idle clip and the mode under one name each', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it("the open agent's clip changed twice in a row: the panel shows the newest, not the one before", () => {
    const shown = {video: IDLE, idle: []};
    run(IDLE_EFFECT, {
      // the same agent (no switch); its clip was OLDER, then IDLE, and now the listing brings NEWEST
      idleAgentKeyRef: {current: '361'}, openedAgentKey: '361', openedIdleLink: '/avatar/idle/newest.mp4',
      mediaMode: 'video', idleVideoUrl: IDLE, idleVideoUrlRef: {current: OLDER},
      setIdleVideoUrl: (v) => shown.idle.push(v),
      setVideoUrl: (f) => { shown.video = typeof f === 'function' ? f(shown.video) : f; },
    });
    expect(shown.idle).toEqual(['/avatar/idle/newest.mp4']);
    expect(shown.video).toBe('/avatar/idle/newest.mp4'); // the idle clip on the panel is replaced
  });

  it("a face's first frame puts the idle clip back under it in the mode the page is in now", () => {
    const p = {liveFace: {url: 'blob:/face/1', shown: false}, videoUrl: null};
    const faceSeen = run(`${FACE_SEEN}\nreturn faceSeen;`, {
      setLiveFace: (f) => { p.liveFace = typeof f === 'function' ? f(p.liveFace) : f; },
      setVideoUrl: (u) => { p.videoUrl = typeof u === 'function' ? u(p.videoUrl) : u; },
      mediaMode: 'video', mediaModeRef: {current: 'audio'}, // just switched to video
      idleVideoUrl: IDLE, idleVideoUrlRef: {current: OLDER},
      faceShown,
    });
    faceSeen();
    expect(p.videoUrl).toBe(IDLE);
  });

  it("the idle clip's own end restarts it in place: it is the idle clip the page has now", () => {
    const calls = {videoUrl: [], playing: []};
    const el = {src: abs(IDLE), currentSrc: abs(IDLE), loads: 0, plays: 0, load() { this.loads += 1; },
      addEventListener() {}, play() { this.plays += 1; return Promise.resolve(); }};
    const handleMediaEnded = run(ENDED, {
      logger: {log() {}}, audioUrl: null, videoUrl: IDLE,
      setIsPlayingResponse: (v) => calls.playing.push(v),
      setAnimatingMessageIndex() {}, setAudioUrl() {},
      idleVideoUrl: IDLE, idleVideoUrlRef: {current: OLDER},
      sameMediaUrl, idleLinkOf: () => IDLE, currentAgent: null, agentData: null,
      failedIdleUrlsRef: {current: new Set()}, setIdleVideoUrl() {}, mediaMode: 'video',
      setVideoUrl: (v) => calls.videoUrl.push(v), videoRef: {current: el}, liveAvatarRef: {current: null},
    }, 'handleMediaEnded');
    handleMediaEnded({target: el});
    jest.advanceTimersByTime(250);
    expect(el.plays).toBe(1); // restarted in place (#222), not reloaded
    expect(el.loads).toBe(0);
    expect(calls.playing).toEqual([]); // and a reply under way is not ended by it
  });

  it("the idle clip's metadata is not taken for the reply's length", () => {
    const durations = [];
    const el = {duration: 4.2, src: abs(IDLE), currentSrc: abs(IDLE)};
    const loaded = run(LOADED, {
      videoRef: {current: el}, setDuration: (d) => durations.push(d), handlePlay() {},
      idleVideoUrl: IDLE, idleVideoUrlRef: {current: OLDER}, sameMediaUrl,
    }, 'handleLoadedMetadata');
    loaded({target: el});
    expect(durations).toEqual([]);
  });

  it('a broken idle clip is dropped (the orb shows), not put back as if it were a reply', () => {
    const calls = {idle: [], video: []};
    const handler = run(ERROR_HANDLER, {
      afterVideoError, idleVideoUrl: IDLE, idleVideoUrlRef: {current: OLDER},
      liveAvatarRef: {current: null}, failedIdleUrlsRef: {current: new Set()},
      setIdleVideoUrl: (v) => calls.idle.push(v), setVideoUrl: (v) => calls.video.push(v),
    }, 'handleVideoError');
    handler({target: {src: abs(IDLE), style: {}}});
    expect(calls.idle).toEqual([null]);
    expect(calls.video).toEqual([null]);
  });
});
