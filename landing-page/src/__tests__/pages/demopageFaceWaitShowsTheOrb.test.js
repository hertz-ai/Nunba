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
import fs from 'fs';
import path from 'path';
import {faceShown, faceHidden, faceFaded} from '../../utils/liveAvatar';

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

// The media column in video mode, driven through the page's own pieces.
function panel({videoUrl = null, idle = IDLE, mediaMode = 'video'} = {}) {
  const p = {videoUrl, liveFace: null, mediaMode};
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
    {mediaMode: p.mediaMode, videoUrl: p.videoUrl, liveFace: p.liveFace}) ? 'video' : 'orb');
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
