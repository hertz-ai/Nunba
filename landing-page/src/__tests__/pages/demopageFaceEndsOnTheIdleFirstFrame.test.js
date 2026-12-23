/**
 * #129, build #38 desktop walk (9 Dec 17:45 IST, Quick Lesson 365, clip
 * 20261209T121132Z_b38_229_129_194_231_quick_lesson_rainbow.mp4, frame xql2.png): at the end of a
 * reply the face faded out over the idle clip and the blend showed two faces at once (two pairs of
 * glasses).  The idle->face switch at the reply's start was clean.
 *
 * Cause: an idle clip drifts from the portrait's pose over its 60 s (Quick Lesson's clip: frame 25
 * is the portrait's framing, frame 1495 is zoomed in with the head tilted back; Sky Helper's clip
 * turns to a profile), while a reply's face ends near the portrait's pose.  The idle clip keeps
 * playing under the face (#129), so the fade blended the face with whatever drifted frame the
 * clip had reached.  Einstein's reply ended while his clip was still near the portrait: no double.
 *
 * Now the idle clip goes back to its first frame, the portrait's own pose, and the face fades out
 * once that frame is on screen.  The effect that attaches a reply's face is cut out of Demopage.js
 * and run as written, as demopageEveryMessageHasItsFace does.
 *
 * Build #39 walk (10 Dec 00:11-00:50 IST, 4 of 4 replies: clips 184030Z t=81.2, 184712Z t=77.3,
 * 191550Z t=75.4, 192805Z t=33.8): the seek to frame 0 landed, yet one frame still showed two
 * faces: the reply face's last pose (and its cooler colour) half over the portrait's pose.  A
 * face that does not end on the idle clip's first frame blends with it in any fade.  The owner
 * asked for a gradual switch (12-03: "make end frame gradually match the start frames"), so the
 * page keeps the fade and the face is to end on the portrait's pose at its source.
 */
import {sameMediaUrl} from '../../utils/idleFace';
import {faceHidden} from '../../utils/liveAvatar';

import fs from 'fs';
import path from 'path';

// CRLF read as LF: a Windows checkout must not hide the markers.
const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'pages', 'Demopage.js'), 'utf8')
  .replace(/\r\n/g, '\n');

function cut(start, end) {
  const a = SRC.indexOf(start);
  if (a < 0) throw new Error(`Demopage marker not found: ${start}`);
  const b = SRC.indexOf(end, a + start.length);
  if (b < 0) throw new Error(`Demopage end marker not found after ${start}: ${end}`);
  return SRC.slice(a, b + end.length);
}

const ATTACH = cut('  useEffect(() => {\n    const live = liveAvatarRef.current;', '  }, [liveFaceUrl]);');

const IDLE = '/avatar/idle/365.mp4';
const FACE = 'blob:/avatar/live/3e8f9dbd91fa.mp4';

// The idle <video> (ref videoRef, src = the panel's link), 41.6 s into its 60 s loop.
function idleElement(src = IDLE, at = 41.6) {
  const el = {
    currentTime: at,
    src, // the element's own src reads back absolute in a browser
    seekedListeners: [],
    getAttribute: (name) => (name === 'src' ? src : null),
    addEventListener(ev, fn) { if (ev === 'seeked') this.seekedListeners.push(fn); },
    // The browser lands the seek and reports it.
    seekLands() { this.seekedListeners.splice(0).forEach((fn) => fn()); },
  };
  return el;
}

// One reply's face on its layer, shown, attached through the page's own effect.
function reply({idle = idleElement(), idleLink = IDLE} = {}) {
  const live = {
    url: FACE, attached: false, requestId: 'msg_1796818304470_pt6v54', cbs: null,
    attach(v, cbs) { this.attached = true; this.cbs = cbs; },
    fallback() {},
  };
  const p = {liveFace: {url: FACE, shown: true}, timers: [], idle};
  const scope = {
    useEffect: (fn) => fn(),
    liveAvatarRef: {current: live},
    liveFaceUrl: FACE,
    liveVideoRef: {current: {}},
    videoRef: {current: idle},
    idleVideoUrlRef: {current: idleLink},
    setIsPlayingResponse: () => {},
    setLiveFace: (u) => { p.liveFace = typeof u === 'function' ? u(p.liveFace) : u; },
    faceHidden,
    sameMediaUrl,
    setAnimatingMessageIndex: () => {},
    typeWithClip: () => {}, // #194 (fork O): a stopped face's line types on (demopageTypingFollowsTheVoice)
    faceEnded: () => {},
    setTimeout: (fn, ms) => { p.timers.push([fn, ms]); return p.timers.length; },
  };
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  new Function(...names, ATTACH)(...names.map((n) => scope[n]));
  // liveAvatar's finish() gives every callback {natural, playedS, cut}: playedS is how far the
  // face was seen (0: never on screen).
  p.ends = () => live.cbs.onEnd({natural: true, playedS: 45.6, cut: false});
  p.stops = (playedS = 3.2) => live.cbs.onStop({natural: false, playedS, cut: false});
  p.fails = () => live.cbs.onFail({natural: false, playedS: 0, cut: false});
  return p;
}

const FADING = {url: FACE, shown: false, hiding: true}; // faceHidden: the layer fades out (300 ms)

describe('#129 a reply face fades out over the idle clip at the portrait pose, never a drifted frame', () => {
  it('at the end of the face the idle clip goes back to its first frame, then the face fades out', () => {
    const p = reply();
    p.ends();
    expect(p.idle.currentTime).toBe(0); // was left at 41.6 s, a drifted frame
    expect(p.liveFace).toEqual({url: FACE, shown: true}); // the face holds while the seek lands
    p.idle.seekLands();
    expect(p.liveFace).toEqual(FADING); // a fade, never a cut (owner 12-03)
  });

  it('a stopped face (barge-in, a new reply) also fades out onto the first frame', () => {
    const p = reply();
    p.stops();
    expect(p.idle.currentTime).toBe(0);
    p.idle.seekLands();
    expect(p.liveFace).toEqual(FADING);
  });

  it('a seek that never reports still lets the face fade out', () => {
    const p = reply();
    p.ends();
    expect(p.timers.length).toBe(1);
    expect(p.timers[0][1]).toBeLessThanOrEqual(300);
    p.timers[0][0]();
    expect(p.liveFace).toEqual(FADING);
    p.idle.seekLands(); // late: nothing more happens
    expect(p.liveFace).toEqual(FADING);
  });

  it('an idle clip already on its first frame: no seek, the face starts its fade straight away', () => {
    const p = reply({idle: idleElement(IDLE, 0)});
    p.ends();
    expect(p.timers.length).toBe(0);
    expect(p.idle.currentTime).toBe(0);
    expect(p.liveFace).toEqual(FADING);
  });

  // rv_129c F1: with no face over it, a seek would be a pose cut on the idle clip itself.
  it('a face stopped while it buffered (never seen) leaves the idle clip where it is', () => {
    const p = reply();
    p.liveFace = {url: FACE, shown: false}; // see-through: its first frame never played
    p.stops(0);
    expect(p.idle.currentTime).toBe(41.6);
    expect(p.timers.length).toBe(0);
    expect(p.liveFace).toBe(null); // never shown: it goes at once (faceHidden)
  });

  it('a face that could not play at all leaves the idle clip where it is', () => {
    const p = reply();
    p.liveFace = {url: FACE, shown: false};
    p.fails();
    expect(p.idle.currentTime).toBe(41.6);
    expect(p.timers.length).toBe(0);
    expect(p.liveFace).toBe(null);
  });

  it('a new reply that took the layer while the seek landed keeps it', () => {
    const p = reply();
    p.ends();
    p.liveFace = {url: 'blob:/avatar/live/next.mp4', shown: false}; // startFace of the next reply
    p.idle.seekLands();
    expect(p.liveFace).toEqual({url: 'blob:/avatar/live/next.mp4', shown: false});
  });

  it("the idle clip is known by the page's URL compare (sameMediaUrl), not the raw string", () => {
    const p = reply({idle: idleElement(`${window.location.origin}${IDLE}`)}); // absolute vs the relative link
    p.ends();
    expect(p.idle.currentTime).toBe(0);
    expect(p.liveFace.shown).toBe(true);
  });

  it("a reply's own clip on the panel is not moved: the face starts its fade straight away", () => {
    const own = idleElement('https://cdn.example/reply-7.mp4', 12.5);
    const p = reply({idle: own});
    p.ends();
    expect(own.currentTime).toBe(12.5);
    expect(p.liveFace.hiding).toBe(true);
  });

  it('no idle clip (the orb of an agent whose clip is not ready): the face starts its fade straight away', () => {
    const p = reply({idle: null, idleLink: null});
    p.ends();
    expect(p.liveFace.hiding).toBe(true);
  });
});
