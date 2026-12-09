/**
 * One turn's faces play one after another (HARTOS a36deb8d4: a reply is spoken sentence by sentence,
 * each sentence its own clip and, on a video turn, its own live face, under one request id).  When a
 * face ends, the page's <video onEnded> (handleMediaEnded) brings the idle clip back 200 ms later, by
 * setting the element's src.  In those 200 ms the face's own end (utils/liveAvatar onEnd -> faceEnded
 * -> the turn's queue) has already started the next sentence's face on the same element; overwriting
 * its src cut it, and that sentence fell back to audio: every other sentence lost its face (read
 * 2026-12-03, hevolve-66e6 asked).  #121 made a reply one face, and #129 moved the face to its own
 * layer over the idle clip: the idle element never holds a face, so it simply restarts when it ends.
 * Demopage is too large to render in a unit test, so the handler is cut out of Demopage.js and run as
 * written, the way the other Demopage tests do.
 */
import fs from 'fs';
import path from 'path';
import {sameMediaUrl} from '../../utils/idleFace';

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

const HANDLER = cut('  const handleMediaEnded = (', '\n  const handleButtonClick');
const IDLE = '/avatar/idle/7.mp4';

function page(liveAvatarRef) {
  const calls = {videoUrl: [], playing: []};
  const el = {src: 'blob:face-1', loads: 0, plays: 0, load() { this.loads += 1; },
    addEventListener() {}, play() { this.plays += 1; return Promise.resolve(); }};
  const scope = {
    logger: {log() {}},
    audioUrl: null,
    videoUrl: 'blob:face-1',
    setIsPlayingResponse: (v) => calls.playing.push(v),
    setAnimatingMessageIndex() {},
    setAudioUrl() {},
    idleVideoUrl: IDLE,
    idleVideoUrlRef: {current: IDLE},
    sameMediaUrl,
    idleLinkOf: () => IDLE,
    currentAgent: null,
    agentData: null,
    failedIdleUrlsRef: {current: new Set()},
    setIdleVideoUrl() {},
    mediaMode: 'video',
    setVideoUrl: (v) => calls.videoUrl.push(v),
    videoRef: {current: el},
    liveAvatarRef,
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  const handleMediaEnded = new Function(...names, `${HANDLER}\nreturn handleMediaEnded;`)(
    ...names.map((n) => scope[n]));
  return {handleMediaEnded, el, calls};
}

describe("a face's end hands the element to the turn's next face", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  // #129: a live face plays on its own layer over the idle clip (the idle element is never handed
  // to a face), so the old guard that skipped the idle clip's restart while a face was live now only
  // froze the idle clip under the face (it has no `loop`): the face faded out onto a still frame.
  it('an idle clip that ends under a live face restarts, so the face fades back onto it moving', () => {
    const {handleMediaEnded, el, calls} = page({current: {url: 'blob:face-2'}});
    el.src = new URL(IDLE, window.location.href).href;
    handleMediaEnded({target: el});
    jest.advanceTimersByTime(250);
    expect(el.plays).toBe(1); // restarted in place (#222)
    expect(el.loads).toBe(0);
    expect(calls.playing).toEqual([]); // the reply under way is not ended by the idle clip
  });

  it('with no face after it, the idle clip comes back as before', () => {
    const {handleMediaEnded, el, calls} = page({current: null});
    handleMediaEnded();
    jest.advanceTimersByTime(250);
    expect(calls.videoUrl).toEqual([IDLE]);
    expect(el.src).toBe(IDLE);
    expect(el.loads).toBe(1);
  });
});

describe("the idle clip's own loop end is not the end of a reply", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  // Review of 2a90aba0 F1: a reply heard without a face plays in the audio element while the idle
  // clip loops in the video element; the idle clip's end cleared isPlayingResponse mid-reply, which
  // unmuted the sighs over the reply and opened the open mic's echo gate (agentVoiceOn).
  it('leaves the reply playing and only restarts the idle clip', () => {
    const {handleMediaEnded, el, calls} = page({current: null});
    el.src = new URL(IDLE, window.location.href).href;
    handleMediaEnded({target: el});
    expect(calls.playing).toEqual([]);
    jest.advanceTimersByTime(250);
    expect(el.plays).toBe(1);
  });

  it("a reply's own end still ends the reply", () => {
    const {handleMediaEnded, el, calls} = page({current: null});
    handleMediaEnded({target: el}); // el.src is the reply's face stream
    expect(calls.playing).toEqual([false]);
  });
});

// #222, owner 8 Dec on build #37: the idle clip showed no picture for a moment at each restart.
// Its end ran the reply-end path: 200 ms on its last frame, then src set and load(), which empties
// the element until the clip can play again.  The idle clip's own end now plays it again in place:
// play() on an ended clip starts it from frame 0 with its last frame still on screen, and fires
// 'play' (applyIdleSound's loop-start rule, #126).
describe('#222 the idle clip loops with no blank moment', () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it('its own end plays it again at once: no reload, no new link, no wait', () => {
    const {handleMediaEnded, el, calls} = page({current: null});
    el.src = new URL(IDLE, window.location.href).href;
    handleMediaEnded({target: el});
    expect(el.plays).toBe(1); // at once, not after 200 ms
    jest.advanceTimersByTime(1000);
    expect(el.loads).toBe(0);
    expect(el.plays).toBe(1);
    expect(el.src).toBe(new URL(IDLE, window.location.href).href);
    expect(calls.videoUrl).toEqual([]);
  });

  it("a reply clip's end still brings the idle clip back by its link", () => {
    const {handleMediaEnded, el, calls} = page({current: null});
    handleMediaEnded({target: el}); // el.src is the reply's clip
    jest.advanceTimersByTime(250);
    expect(calls.videoUrl).toEqual([IDLE]);
    expect(el.src).toBe(IDLE);
    expect(el.loads).toBe(1);
  });
});

// #129 (g): the idle clip now restarts under a live face (above), and each restart loads its
// metadata again.  The subtitle's typing time is the reply's (its estimate when it came, or its
// audio's length); the idle clip's few seconds overwrote it on every loop.  The idle clip still plays.
describe("the idle clip's metadata is not the reply's length", () => {
  const LOADED = cut('  const handleLoadedMetadata = (', '\n  const handleLoadedMetadataaudio');

  function loaded(src) {
    const calls = {duration: [], plays: 0};
    const el = {duration: 4.2, src, currentSrc: src};
    const scope = {
      videoRef: {current: el},
      setDuration: (d) => calls.duration.push(d),
      handlePlay: () => { calls.plays += 1; },
      idleVideoUrlRef: {current: IDLE},
      sameMediaUrl,
    };
    const names = Object.keys(scope);
    // eslint-disable-next-line no-new-func
    const fn = new Function(...names, `${LOADED}\nreturn handleLoadedMetadata;`)(
      ...names.map((n) => scope[n]));
    fn({target: el});
    return calls;
  }

  it("the idle clip's restart leaves the subtitle's time alone and still plays", () => {
    const calls = loaded(new URL(IDLE, window.location.href).href);
    expect(calls.duration).toEqual([]);
    expect(calls.plays).toBe(1);
  });

  it("a reply's own video still sets the subtitle's time", () => {
    const calls = loaded('https://cdn.example/reply-7.mp4');
    expect(calls.duration).toEqual([4.2]);
    expect(calls.plays).toBe(1);
  });
});
