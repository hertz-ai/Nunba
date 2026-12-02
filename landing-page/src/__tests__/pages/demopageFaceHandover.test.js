/**
 * One turn's faces play one after another (HARTOS a36deb8d4: a reply is spoken sentence by sentence,
 * each sentence its own clip and, on a video turn, its own live face, under one request id).  When a
 * face ends, the page's <video onEnded> (handleMediaEnded) brings the idle clip back 200 ms later, by
 * setting the element's src.  In those 200 ms the face's own end (utils/liveAvatar onEnd -> faceEnded
 * -> the turn's queue) has already started the next sentence's face on the same element; overwriting
 * its src cut it, and that sentence fell back to audio: every other sentence lost its face (read
 * 2026-12-03, hevolve-66e6 asked).  The idle clip now comes back only when no face holds the element.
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
  const el = {src: 'blob:face-1', loads: 0, load() { this.loads += 1; },
    addEventListener() {}, play() { return Promise.resolve(); }};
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

  it("the next sentence's face started in the 200 ms keeps the element", () => {
    const liveAvatarRef = {current: null};
    const {handleMediaEnded, el, calls} = page(liveAvatarRef);
    handleMediaEnded();
    // liveAvatar's own 'ended' -> faceEnded -> the turn's queue starts the next face
    liveAvatarRef.current = {url: 'blob:face-2'};
    el.src = 'blob:face-2';
    jest.advanceTimersByTime(250);
    expect(el.src).toBe('blob:face-2');
    expect(el.loads).toBe(0);
    expect(calls.videoUrl).not.toContain(IDLE);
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
    expect(el.loads).toBe(1);
  });

  it("a reply's own end still ends the reply", () => {
    const {handleMediaEnded, el, calls} = page({current: null});
    handleMediaEnded({target: el}); // el.src is the reply's face stream
    expect(calls.playing).toEqual([false]);
  });
});
