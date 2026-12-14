/**
 * #229, owner 9 Dec (build #37): the panel went black when a face reply started after the voice
 * orb: 2.1 s (8 Dec 23:39, clip 20261208T180733Z), 3.6 s (9 Dec 01:33, clip 20261208T200224Z), and
 * 2.2 s between two face pieces of one turn.
 *
 * Cause: the reply's face layer (#129) is see-through until its first frame plays, and it lived
 * inside the panel's video branch.  A face starting on a panel with no clip on it (the orb of a
 * voice-only reply, #193, or an agent whose idle clip is not ready) switched the panel from the
 * orb to that branch at once, so the panel showed only the see-through layer over the black
 * column until the face's first frame; startFace also put the idle clip back at that moment,
 * a new element that is itself empty until it loads.
 *
 * Now the face layer sits beside the panel's branches (it keeps its element while the panel goes
 * from the orb to the face), the panel leaves the orb only once a picture can be seen (an idle
 * clip, or the face's first frame), and the idle clip goes back under the face at that first
 * frame (faceSeen), so the face's end still fades onto it (#185).
 *
 * Demopage is too large to render here, so each piece is cut out of its source and run as
 * written, the way the other Demopage tests read it (demopageVoiceOnlyReplyShowsTheOrb).
 */
import {faceShown, faceHidden, faceFaded} from '../../utils/liveAvatar';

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
  return SRC.slice(a, b);
}

function run(code, scope) {
  const names = Object.keys(scope);
  // eslint-disable-next-line no-new-func
  return new Function(...names, code)(...names.map((n) => scope[n]));
}

const count = (text, what) => text.split(what).length - 1;
// Lets the page's promise callbacks run (a fade's `ready`).
const settle = () => new Promise((r) => setTimeout(r, 0));

// The face's first frame, as the page writes it (both layouts' face layer call it).
const FACE_SEEN = `${cut('  const faceSeen = () => {', '\n  };')}\n  };`;
// The main layout (no upload/PDF), its video branch, and the branch's condition.
const MAIN = cut('                  {!uploadedImage && !uploadedPdf ? (', '\n                  ) : (');
const BRANCH_START = "                      {mediaMode === 'video' && ";
const VIDEO_BRANCH = cut(BRANCH_START, "                      ) : mediaMode === 'video' ? (");
const BRANCH_COND = cut(BRANCH_START, ' ? (\n').trim().slice(1); // the JSX '{' goes
const LAYER_MARK = '{/* #229: the face layer beside the branches';
const LAYER = cut(LAYER_MARK, '/>');
const LAYER_COND = cut(`${LAYER_MARK}`, ' && (\n').split('\n').pop().trim().slice(1);
const START_FACE = cut('  const startFace = useCallback((data, stream) => {', '\n  }, [playPushedTts]);');

const IDLE = '/avatar/idle/1796757290938.mp4';
const IDLE_B = '/avatar/idle/1796819362956.mp4'; // Sky Helper, built on #38 (walk 18:19-18:21)

// #229 (build #38 walk): the panel's clip layer's first frame (its onPlaying), the end of its fade-in
// (its transitionend, or a 300 ms timer), and the effect that forgets both when the clip's element
// goes.  Cut when a test uses them.
const CLIP_PLAYS = () => `${cut('  const clipPlays = ', '\n')}\nreturn clipPlays;`;
const CLIP_FADED_IN = () => `${cut('  const clipFadedIn = ', '\n')}\nreturn clipFadedIn;`;
// The effect that starts the 300 ms fallback once the layer's fade has begun.
const CLIP_FADE_TIMER = () => cut(
  '    if (!videoUrl || clipSeen !== videoUrl || clipIn === videoUrl) return undefined;',
  '\n  }, [clipSeen, videoUrl, clipIn]);');
const CLIP_GONE = () => cut('    setClipSeen(null); setClipIn(null);', '\n');

// The media column in video mode, driven through the page's own pieces.  `seen`: the clip on the
// panel at the start has played its first frame and faded in (it is on screen) unless a test says
// otherwise.
function panel({videoUrl = null, idle = IDLE, mediaMode = 'video', seen = videoUrl} = {}) {
  const p = {videoUrl, liveFace: null, mediaMode, clipSeen: seen, clipIn: seen, timers: []};
  const setClipSeen = (u) => { p.clipSeen = typeof u === 'function' ? u(p.clipSeen) : u; };
  const setClipIn = (u) => { p.clipIn = typeof u === 'function' ? u(p.clipIn) : u; };
  // A clip put on the panel or taken off (the idle-agent effect, a mode switch, a voice reply),
  // then the page's effect on [videoUrl, mediaMode], which React runs only when one of them
  // changed since the last commit.  faceSeen only ever puts one on.
  let deps = [p.videoUrl, p.mediaMode];
  p.setClip = (url) => {
    p.videoUrl = url;
    if (deps[0] !== p.videoUrl || deps[1] !== p.mediaMode) {
      run(CLIP_GONE(), {videoUrl: p.videoUrl, mediaMode: p.mediaMode, setClipSeen, setClipIn});
    }
    deps = [p.videoUrl, p.mediaMode];
    p.commit();
  };
  // The layer's element: its opacity transition (getAnimations), under way once fadeBegins().
  p.anims = [];
  p.fadeBegins = async () => {};
  // A commit: the page's fallback-timer effect runs again (its cleanup first).
  let timerId = 0;
  p.commit = () => {
    if (p.cleanup) p.cleanup();
    p.cleanup = run(CLIP_FADE_TIMER(), {
      videoUrl: p.videoUrl, clipSeen: p.clipSeen, clipIn: p.clipIn, setClipIn,
      videoRef: {current: {getAnimations: () => p.anims}},
      setTimeout: (fn, ms) => { timerId += 1; p.timers.push([fn, ms, timerId]); return timerId; },
      clearTimeout: (id) => { p.timers = p.timers.filter(([, , t]) => t !== id); },
    });
  };
  // The clip layer's first frame plays (its onPlaying, with the element as currentTarget), and
  // the commit that makes the layer opaque.  `fade: false`: no opacity transition is running.
  p.clipPlays = ({fade = true} = {}) => {
    let begin = () => {};
    p.anims = fade ? [{transitionProperty: 'opacity', ready: new Promise((r) => { begin = r; })}] : [];
    p.fadeBegins = async () => { begin(); await settle(); };
    run(CLIP_PLAYS(), {setClipSeen})(
      {currentTarget: {getAttribute: (name) => (name === 'src' ? p.videoUrl : null)}});
    p.commit();
  };
  // The layer's opacity transition ends (its onTransitionEnd), as rendered now.
  p.transitionEnds = () => {
    run(CLIP_FADED_IN(), {clipSeen: p.clipSeen, videoUrl: p.videoUrl, setClipIn})();
    p.commit();
  };
  // The 300 ms fallback timer fires (no transitionend came).
  p.fadeTimerFires = () => { p.timers.splice(0).forEach(([fn]) => fn()); p.commit(); };
  const faceSeen = run(`${FACE_SEEN}\nreturn faceSeen;`, {
    setLiveFace: (f) => { p.liveFace = typeof f === 'function' ? f(p.liveFace) : f; },
    setVideoUrl: (u) => { p.videoUrl = typeof u === 'function' ? u(p.videoUrl) : u; },
    mediaModeRef: {current: mediaMode},
    idleVideoUrlRef: {current: idle},
    faceShown,
  });
  // startFace's own step for the layer (setLiveFace({url, shown: false})).
  p.faceStarts = (url = 'blob:/face/1') => { p.liveFace = {url, shown: false}; };
  p.firstFrame = () => faceSeen();
  p.faceEnds = () => { p.liveFace = faceHidden(p.liveFace, p.liveFace.url); };
  p.faded = () => { p.liveFace = faceFaded(p.liveFace); };
  // 'video' (idle clip and face) or 'orb' (the `) : mediaMode === 'video' ? (` branch).
  p.shows = () => (run(`return Boolean(${BRANCH_COND});`,
    {mediaMode: p.mediaMode, videoUrl: p.videoUrl, liveFace: p.liveFace, clipSeen: p.clipSeen,
      clipIn: p.clipIn})
    ? 'video' : 'orb');
  p.layer = () => run(`return Boolean(${LAYER_COND});`, {mediaMode: p.mediaMode, liveFace: p.liveFace});
  return p;
}

describe('#229 a face after the orb: the orb shows while the face buffers, never a black panel', () => {
  it('the orb stays until the first frame; then the face, with the idle clip back under it', () => {
    const p = panel(); // the orb of a voice-only reply (#193): no clip on the panel
    p.faceStarts();
    expect(p.shows()).toBe('orb'); // was the see-through layer over the black column
    expect(p.layer()).toBe(true); // the face loads over the orb meanwhile
    expect(p.videoUrl).toBeNull();
    p.firstFrame();
    expect(p.liveFace).toEqual({url: 'blob:/face/1', shown: true});
    expect(p.videoUrl).toBe(IDLE);
    expect(p.shows()).toBe('video');
    p.clipPlays(); // the idle clip plays and fades in under the face
    p.transitionEnds();
    p.faceEnds(); // #185: the face fades out onto the idle clip, not the orb
    expect(p.shows()).toBe('video');
    p.faded();
    expect(p.liveFace).toBeNull();
    expect(p.shows()).toBe('video');
  });

  it('an agent with no idle clip yet: the orb under the fading face and while the next piece buffers', () => {
    const p = panel({idle: null}); // Face Test Cut at 01:33 on #37, her clip not on the page (#230)
    p.faceStarts('blob:/face/1');
    expect(p.shows()).toBe('orb');
    p.firstFrame();
    expect(p.videoUrl).toBeNull();
    expect(p.shows()).toBe('video'); // the face alone
    p.faceEnds();
    expect(p.shows()).toBe('orb'); // the face fades out over the orb, not over black
    expect(p.layer()).toBe(true);
    p.faceStarts('blob:/face/2'); // the turn's next piece takes the layer before the fade ends
    expect(p.shows()).toBe('orb'); // was 2.2 s of black between the two pieces
    p.firstFrame();
    expect(p.shows()).toBe('video');
  });

  it('an idle clip on screen stays under a buffering face: never the orb in the middle of a reply', () => {
    const p = panel({videoUrl: IDLE});
    p.faceStarts();
    expect(p.shows()).toBe('video');
    p.firstFrame();
    expect(p.videoUrl).toBe(IDLE);
  });

  it("a reply's own clip on the panel is kept at the first frame", () => {
    const p = panel({videoUrl: 'https://cdn.example/reply-7.mp4'});
    p.faceStarts();
    p.firstFrame();
    expect(p.videoUrl).toBe('https://cdn.example/reply-7.mp4');
  });

  it('voice mode: no face layer and no clip put on the panel', () => {
    const p = panel({mediaMode: 'audio'});
    p.faceStarts();
    expect(p.layer()).toBe(false);
    p.firstFrame();
    expect(p.videoUrl).toBeNull();
  });
});

// #229 failed on the build #38 walk (clip 20261209T124610Z, t=316.4-320.1): Sky Helper, just
// built, was opened on the orb; its idle clip's link came, the panel left the orb at once, and the
// clip's new <video>, empty until its first frame, showed the black column for 1.4 s.
describe('#229 a clip put on the orb panel: the orb stays until the clip\'s first frame', () => {
  it('a clip link whose first frame has not played is not a picture: the orb shows', () => {
    const p = panel({videoUrl: IDLE, seen: null});
    expect(p.shows()).toBe('orb'); // was 'video': the empty element over the black column
  });

  it('an agent opened on the orb: its idle clip shows at its first frame, the orb until then', () => {
    const p = panel(); // Sky Helper opened: no clip on the panel yet
    expect(p.shows()).toBe('orb');
    p.setClip(IDLE_B); // the idle-agent effect gives the panel the agent's idle link
    expect(p.shows()).toBe('orb');
    p.clipPlays();
    expect(p.clipSeen).toBe(IDLE_B); // the layer fades in over the orb
    expect(p.shows()).toBe('orb');
    p.transitionEnds();
    expect(p.shows()).toBe('video');
  });

  it("a switch to another agent's clip: the orb until the new clip plays, not an empty panel", () => {
    const p = panel({videoUrl: IDLE});
    expect(p.shows()).toBe('video');
    p.setClip(IDLE_B);
    expect(p.shows()).toBe('orb');
    p.transitionEnds(); // the old clip's fade-out ends: that is not the new clip faded in
    expect(p.shows()).toBe('orb');
    p.clipPlays();
    p.transitionEnds();
    expect(p.shows()).toBe('video');
  });

  it('a clip taken off and put back (a voice reply, Text then Video) loads again: the orb until it plays', () => {
    const p = panel({videoUrl: IDLE});
    p.setClip(null); // its element goes
    expect(p.clipSeen).toBeNull();
    expect(p.clipIn).toBeNull();
    expect(p.shows()).toBe('orb');
    p.setClip(IDLE); // the same link, a new element
    expect(p.shows()).toBe('orb');
    p.clipPlays();
    p.transitionEnds();
    expect(p.shows()).toBe('video');
  });

  it('a reply clip that fails puts idle A back: the orb until A plays again, not its empty element (rv_page_NO r4)', () => {
    const REPLY_B = '/video/reply/1796819370001.mp4';
    const p = panel({videoUrl: IDLE}); // idle A on screen
    expect(p.shows()).toBe('video');
    p.setClip(REPLY_B); // a reply's clip
    expect(p.shows()).toBe('orb');
    p.setClip(IDLE); // B failed: handleVideoError puts A back, and the element loads A again
    expect(p.clipSeen).toBeNull();
    expect(p.clipIn).toBeNull();
    expect(p.shows()).toBe('orb'); // was 'video': A counted as on screen while its element was empty
    p.clipPlays();
    p.transitionEnds();
    expect(p.shows()).toBe('video');
  });

  it("X -> Y -> X before Y's clip plays: X's clip loads again under the orb (rv_page_NO r4)", () => {
    const p = panel({videoUrl: IDLE}); // agent X's clip on screen
    p.setClip(IDLE_B); // agent Y opened
    p.setClip(IDLE); // back to X before Y's clip played: X's element loads it again
    expect(p.shows()).toBe('orb'); // was 'video' over the empty element
    p.clipPlays();
    p.transitionEnds();
    expect(p.shows()).toBe('video');
  });

  it('the same link set again is no new load: the clip stays on screen', () => {
    const p = panel({videoUrl: IDLE});
    p.setClip(IDLE);
    expect(p.shows()).toBe('video');
  });

  it('a mode other than video forgets the clip: back in video it loads again', () => {
    const p = panel({videoUrl: IDLE});
    p.mediaMode = 'text';
    p.setClip(IDLE);
    expect(p.clipSeen).toBeNull();
  });

  it('a face that ends before the idle clip under it played fades out over the orb, not black', () => {
    const p = panel();
    p.faceStarts();
    p.firstFrame(); // the idle clip is put back under the face (faceSeen)
    expect(p.shows()).toBe('video');
    p.faceEnds();
    expect(p.shows()).toBe('orb');
    p.clipPlays();
    p.transitionEnds();
    expect(p.shows()).toBe('video');
  });

  it('the clip fades in over the orb: the orb stays for the 300 ms fade, gone after it (owner 12-03)', async () => {
    const p = panel();
    p.setClip(IDLE_B);
    p.clipPlays(); // its first frame; the layer is made opaque
    expect(p.clipSeen).toBe(IDLE_B);
    expect(p.shows()).toBe('orb'); // the orb is still under the clip, never a dark panel
    // No fallback timer yet: the fade has not begun, and a timer from here ran out a frame
    // before the fade did (Cypress: the orb left at 0.99 opacity).
    expect(p.timers).toEqual([]);
    await p.fadeBegins(); // the opacity transition is under way
    expect(p.timers.map(([, ms]) => ms)).toEqual([300]); // the face layer's 300 ms
    expect(p.shows()).toBe('orb'); // 0-299 ms of the fade
    p.fadeTimerFires(); // 300 ms, with no transitionend
    expect(p.shows()).toBe('video'); // the fade is over: the orb goes
  });

  it('transitionend is the main signal: it takes the orb away and drops the fallback timer', async () => {
    const p = panel();
    p.setClip(IDLE_B);
    p.clipPlays();
    await p.fadeBegins();
    p.transitionEnds();
    expect(p.shows()).toBe('video');
    expect(p.timers).toEqual([]);
  });

  it('a layer with no fade running (already opaque) starts the fallback in the commit that made it opaque', async () => {
    const p = panel();
    p.setClip(IDLE_B);
    p.clipPlays({fade: false});
    await settle();
    expect(p.timers.map(([, ms]) => ms)).toEqual([300]);
    p.fadeTimerFires();
    expect(p.shows()).toBe('video');
  });
});

describe('#229 the clip layer keeps its element while the panel goes from the orb to the clip', () => {
  const CLIP_MARK = '{/* #229 (build #38 walk): the clip layer beside the branches';
  it('the main layout has one clip layer, after its branches and under the face layer', () => {
    expect(VIDEO_BRANCH).not.toContain('ref={videoRef}');
    expect(count(MAIN, 'ref={videoRef}')).toBe(1);
    const at = MAIN.indexOf(CLIP_MARK);
    expect(at).toBeGreaterThan(MAIN.lastIndexOf('                      ) : null}'));
    expect(at).toBeLessThan(MAIN.indexOf(LAYER_MARK));
    expect(MAIN.indexOf('ref={videoRef}')).toBeGreaterThan(at);
    expect(MAIN.indexOf('ref={videoRef}')).toBeLessThan(MAIN.indexOf(LAYER_MARK));
  });

  it('the clip layer is see-through until its first frame and reports that frame', () => {
    const layer = cut(CLIP_MARK, '/>');
    expect(layer).toContain('onPlaying={clipPlays}');
    expect(layer).toContain('onTransitionEnd={clipFadedIn}'); // the orb goes when its fade-in ends
    expect(layer).toContain("clipSeen === videoUrl ? 'opacity-100' : 'opacity-0'");
    expect(layer).not.toContain('animate-fade-in'); // its 'both' fill would hold it at opacity 1
    // It fades in at its first frame like the face layer, never a cut (owner 12-03; rv_page_NO r3).
    expect(layer).toContain('transition-opacity duration-300');
  });
});

describe('#229 the face layer keeps its element while the panel goes from the orb to the face', () => {
  it('the main layout has one face layer, after its branches, not inside the video branch', () => {
    expect(VIDEO_BRANCH).not.toContain('liveVideoRef');
    expect(count(MAIN, 'ref={liveVideoRef}')).toBe(1);
    expect(MAIN.indexOf(LAYER_MARK)).toBeGreaterThan(MAIN.lastIndexOf('                      ) : null}'));
    expect(LAYER).toContain('ref={liveVideoRef}');
  });

  it("every face layer (main and upload/PDF layouts) runs the page's first-frame step", () => {
    expect(count(SRC, 'ref={liveVideoRef}')).toBe(2);
    expect(count(SRC, 'onPlaying={faceSeen}')).toBe(2);
    expect(SRC).not.toContain('onPlaying={() => setLiveFace(faceShown)}');
  });

  it('startFace puts no clip on the panel: the idle clip goes back at the first frame', () => {
    expect(START_FACE).not.toContain('setVideoUrl');
  });
});
